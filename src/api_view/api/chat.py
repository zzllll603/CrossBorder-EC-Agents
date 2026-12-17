"""网页聊天接口：把浏览器、Agent 图和会话持久化连接在一起。

本模块不负责回答问题，也不会直接访问 ERP。真正的规划、模型调用、MCP
工具调用都在 ``src.agent`` 中完成；这里是 Web 层的调度器，主要负责：

* 接收前端消息，并定位该用户的 Agent 会话；
* 将 Agent 图的内部事件转换为浏览器可实时消费的 SSE 事件；
* 保存聊天界面需要展示的消息，以及 Agent 下次恢复时所需的图状态；
* 在采购订单审批、信息补齐等需要人工决策的业务节点暂停和恢复。

关键设计：

* 双模式流：``messages`` 用于 token 和工具输出，``values`` 用于图状态；
* 子图也会输出事件，因此每项数据形式为 ``(namespace, mode, data)``；
* 先处理 ``values`` 中的中断，防止审批请求被当作普通回复继续输出；
* ``display_messages`` 是给用户看的聊天记录，和 LangGraph 内部状态分开保存；
* SSE 协议包括 ``token``、``tool_start``、``interrupt``、``done`` 等事件。
"""
import asyncio
import json
import uuid
from typing import AsyncGenerator
from datetime import datetime

import anyio
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from langgraph.types import Command

from ..agent_loader import agent_loader
from ..auth import CurrentUser
from ..chat_progress import ChatTaskProgress
from .ownership import require_owned_thread
from ...agent.schema import ChatRequest, ResumeRequest
from ...agent.log_utils import web_logger

router = APIRouter(prefix="/api/chat", tags=["chat"])


def sse_event(event: str, data: dict) -> str:
    """将字典编码成一条浏览器能识别的 Server-Sent Event。

    SSE 是保持一个 HTTP 响应不断输出事件的协议。前端根据 ``event`` 字段
    分流处理，例如 ``token`` 追加到回答气泡，``tool_start`` 显示“查询中”。
    最后的双换行是协议规定的事件结束符，缺失时浏览器会继续缓冲而不触发回调。
    ``ensure_ascii=False`` 则让中文以可读的 UTF-8 文本发送。
    """
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# Harness 阶段 → 前端展示文案
PHASE_LABELS = {
    "planning": "📝 规划中",
    "executing": "⚙️ 执行中",
    "reviewing": "🔍 审查中",
    "result": "📊 已完成",
    "thinking": "💭 思考中",
}


from ...agent.observability import traced_stream, traced_config, event


def interrupt_payload(interrupt_item) -> dict | None:
    value = getattr(interrupt_item, "value", interrupt_item)
    if not isinstance(value, dict):
        return None
    if value.get("type") == "listing_review":
        return {**value, "interrupt_type": "listing_review"}
    if value.get("type") == "order_info_request":
        return {
            "interrupt_type": "order_info_supplement",
            "missing_fields": value.get("missing_fields", []),
            "message": value.get("message", ""),
            "extracted_data": value.get("current_data", {}),
        }
    args = value.get("action_requests", value.get("tool_args", value))
    return {"interrupt_type": "hitl_approval", "tool_name": value.get("tool_name", ""),
            "tool_args": args, "order_data": args}


@traced_stream
async def stream_chat_response(
    message: str,
    thread_id: str,
    user_id: str = "default_user",
    username: str = "用户",
    resume_data: dict = None,
) -> AsyncGenerator[str, None]:
    """运行一次聊天图，并把其过程逐步转换为 SSE。

    ``thread_id`` 是会话 ID 而非单次 HTTP 请求 ID。LangGraph 使用它读取上轮
    checkpoint，因此同一个对话可以保留上下文、待办和未完成的审批节点。

    当 ``resume_data`` 存在时，用户不是在提出新问题，而是在回复此前的审批或
    补充信息表单。此时用 ``Command(resume=...)`` 从原图暂停位置继续；若错误地
    当成新消息提交，订单审批上下文会丢失。
    """
    # 每个用户有独立 AgentSession（含 Proxy、中间件缓存和 SandboxManager 映射）。
    # 这是业务隔离边界，避免 A 用户的文件、工具状态或上下文泄漏给 B 用户。
    session = await agent_loader.get_session(user_id, username)
    # thread_id 让图状态持久化到同一会话；traced_config 只附加链路追踪元数据。
    config = traced_config(agent_loader.create_config(thread_id, user_id))
    if resume_data is not None:
        decisions = resume_data.get('decisions', []) if isinstance(resume_data, dict) else []
        if resume_data.get("decision") in ("approve", "revise", "reject"):
            decisions = [{"type": resume_data["decision"]}]
        event(
            'hitl.resume',
            event_input={'decisions': decisions},
            event_output={'resume_requested': True},
            approved=any(d.get('type')=='approve' for d in decisions if isinstance(d,dict)),
            rejected=any(d.get('type')=='reject' for d in decisions if isinstance(d,dict)),
        )

    # 展示消息在取得会话运行锁后再加载，避免覆盖已完成的上一条请求。
    display_messages = []
    assistant_index = None
    message_id = str(uuid.uuid4())
    message_timestamp = datetime.now().isoformat()
    if resume_data is not None:
        current_input = Command(resume=resume_data)
    else:
        current_input = {"messages": [{"role": "user", "content": message}]}

    # 当前助手消息累积缓冲：浏览器需要立即看到 token，数据库则应在结束后保存
    # 一条完整的 assistant 消息，因此需要在流过程中暂存内容和工具调用信息。
    assistant_content = ""
    tool_calls_buffer = []
    calls_by_id: dict[str, dict] = {}
    streaming_call_ids: dict[tuple, str] = {}
    thinking_emitted = False
    phase = "thinking"  # 当前阶段: thinking → planning → executing → reviewing → result
    last_phase = "thinking"  # 上次已发射的阶段（去重）
    last_todos_sig = None  # 上次已发射的 todo 列表签名（去重）
    last_review_sig = None
    run_id = uuid.uuid4().hex
    harness_trace: list = []  # Harness 阶段流转 trace（P3 可观测）
    operations_steps: dict[str, str] = {}
    progress = ChatTaskProgress()
    first_root_values = True
    history_loaded = False
    saved = False
    paused = False
    needs_resume_separator = False

    def progress_event(entry: dict) -> str:
        return sse_event("task_progress", {"messageId": message_id, "entry": entry})

    async def save_messages(*, interrupted=False):
        nonlocal saved, assistant_index
        if assistant_index is not None or assistant_content or tool_calls_buffer or progress.entries:
            snapshot = {
                "id": message_id,
                "role": "assistant",
                "content": assistant_content,
                "toolCalls": tool_calls_buffer,
                "taskProgress": progress.entries,
                "timestamp": message_timestamp,
                "interrupted": interrupted,
            }
            if assistant_index is None:
                assistant_index = len(display_messages)
                display_messages.append(snapshot)
            else:
                display_messages[assistant_index] = snapshot
        await agent_loader.save_display_messages(thread_id, display_messages)
        saved = True

    async def save_run(status: str):
        try:
            await agent_loader.save_harness_trace(
                thread_id, harness_trace, run_id=run_id, status=status, resumed=resume_data is not None,
            )
        except Exception as exc:
            web_logger.warning(f"Harness trace save failed: {type(exc).__name__}")

    async def persist_partial():
        if not history_loaded or saved:
            return
        try:
            await save_messages(interrupted=paused)
        except Exception as exc:
            web_logger.warning("Partial chat progress save failed: %s", type(exc).__name__)

    # 同一用户的整个流串行运行，避免两个会话同时覆盖 /tmp、/workspace 中的文件。
    # ContextVar 让图表、文档、Skill 工具在并发用户之间取到正确的稳定 Proxy。
    from ...agent.backends.sandbox_holder import bind_sandbox, reset_sandbox
    from ...agent.backends.sandbox_manager import sandbox_manager
    from ...agent.runtime_context import bind_runtime, reset_runtime

    import time
    lock_started = time.perf_counter()
    # 业务上同一用户的两个请求不能并行：它们会竞争同一沙箱与 Agent 状态，
    # 进而可能出现工具输出串到另一条消息、订单状态被覆盖等问题。
    await session.run_lock.acquire()
    event(
        'request.lock_wait',
        event_input={'resource': 'user_run_lock'},
        event_output={'acquired': True},
        duration_ms=(time.perf_counter()-lock_started)*1000,
    )
    lease_acquired = sandbox_manager.acquire_lease(user_id)
    sandbox_token = bind_sandbox(user_id)
    runtime_tokens = bind_runtime(user_id, agent_loader.store)

    try:
        display_messages = await agent_loader.get_display_messages(thread_id)
        history_loaded = True
        latest = display_messages[-1] if display_messages else {}
        if resume_data is not None and latest.get("role") == "assistant" and latest.get("interrupted"):
            assistant_index = len(display_messages) - 1
            message_id = latest["id"]
            message_timestamp = latest["timestamp"]
            assistant_content = latest.get("content", "")
            needs_resume_separator = bool(assistant_content.strip())
            tool_calls_buffer = [dict(call) for call in latest.get("toolCalls") or []]
            calls_by_id = {call["id"]: call for call in tool_calls_buffer}
            progress = ChatTaskProgress(latest.get("taskProgress") or [])
        elif resume_data is None:
            display_messages.append({
                "id": str(uuid.uuid4()),
                "role": "user",
                "content": message,
                "timestamp": message_timestamp,
            })
        yield sse_event("assistant_start", {
            "messageId": message_id, "content": assistant_content, "toolCalls": tool_calls_buffer,
            "taskProgress": progress.entries, "timestamp": message_timestamp,
        })
        if resume_data is not None:
            if entry := progress.resume_review():
                yield progress_event(entry)
            if entry := progress.phase("executing", detail="已恢复执行"):
                yield progress_event(entry)
        # 前端的“思考中”只是 UI 加载状态，不是向用户暴露模型的隐式推理内容。
        yield sse_event("thinking", {"status": "start"})

        # 同时订阅：messages（文本/工具）、values（图状态/中断）、custom（评分器）。
        # subgraphs=True 可使主 Agent 委派给 analyst、order 等子 Agent 的事件也可见。
        async for namespace, chunk_type, chunk in session.agent.astream(
            input=current_input,
            config=config,
            stream_mode=["messages", "values", "custom"],
            subgraphs=True,
        ):
            # ===== 2. values：读取图状态，不直接作为聊天文本显示 =====
            # 中断必须先于 messages 处理：一旦图暂停，前端应转到审批/补齐表单，
            # 而不是继续把后续内部消息误当作普通回答渲染出来。
            if chunk_type == "values":
                if isinstance(chunk, dict):
                    if not namespace and chunk.get("review_decision"):
                        decision = chunk["review_decision"]
                        signature = json.dumps(decision, ensure_ascii=False, sort_keys=True)
                        if signature != last_review_sig:
                            last_review_sig = signature
                            # Langfuse 由生成决策的中间件上报，此处只保存业务轨迹。
                            harness_trace.append({"type": "review_decision", **decision,
                                                  "timestamp": datetime.now().isoformat()})
                    # Harness 中间件把业务阶段写入 state.phase。这里将机器状态翻译
                    # 成前端可读进度，如“规划中 -> 执行中 -> 审查中”。
                    new_phase = chunk.get("phase") if not namespace else None
                    if not namespace and first_root_values:
                        first_root_values = False
                        # 第一份 values 可能仍含上轮已经完成的 phase/todos。
                        if resume_data is None and new_phase not in ("planning", "thinking"):
                            new_phase = None
                            if chunk.get("todos") is not None:
                                last_todos_sig = json.dumps(chunk["todos"], ensure_ascii=False, sort_keys=True)
                    if new_phase and new_phase != last_phase:
                        last_phase = new_phase
                        phase = new_phase
                        label = PHASE_LABELS.get(new_phase, new_phase)
                        harness_trace.append({
                            "type": "phase",
                            "phase": new_phase,
                            "label": label,
                            "timestamp": datetime.now().isoformat(),
                        })
                        yield sse_event("phase", {
                            "phase": new_phase,
                            "label": label,
                        })
                        if entry := progress.phase(new_phase):
                            yield progress_event(entry)

                    # TodoListMiddleware 写入的是执行计划，不等价于 ERP 订单数据；
                    # 它仅让用户知道 Agent 正在完成哪些步骤。
                    todos = chunk.get("todos") if not namespace else None
                    if todos is not None:
                        todos_sig = json.dumps(todos, ensure_ascii=False, sort_keys=True)
                        if todos_sig != last_todos_sig:
                            last_todos_sig = todos_sig
                            for entry in progress.plan(todos):
                                yield progress_event(entry)
                            plan_items = [
                                {
                                    "id": f"todo-{i}",
                                    "content": t.get("content", ""),
                                    "status": t.get("status", "pending"),
                                }
                                for i, t in enumerate(todos)
                            ]
                            if plan_items:
                                yield sse_event("todo_update", {
                                    "phase": "planning",
                                    "todos": plan_items,
                                })

                    # LangGraph 新版常使用 __interrupt__，兼容旧图中的 interrupts。
                    # 中断不是程序错误，而是“需要人做业务决定”的正常控制流。
                    interrupts = chunk.get("__interrupt__") or chunk.get("interrupts")
                    if interrupts:
                        paused = True
                        if entry := progress.phase("reviewing", status="awaiting_review", detail="等待人工处理"):
                            yield progress_event(entry)
                        if entry := progress.review("awaiting_review"):
                            yield progress_event(entry)
                        await save_messages(interrupted=True)
                        await save_run("interrupted")
                        for interrupt_item in interrupts:
                            payload = interrupt_payload(interrupt_item)
                            if payload:
                                yield sse_event("interrupt", payload)

                        # HTTP 流到此结束，但业务会话未完成。interrupted=True 会让
                        # 前端保留该会话并等待用户调用 /resume。
                        yield sse_event("done", {"thread_id": thread_id, "interrupted": True})
                        return
                continue

            # ===== 3. custom：中间件主动发出的结构化领域事件 =====
            if chunk_type == "custom":
                if isinstance(chunk, dict):
                    ev_type = chunk.get("type", "")
                    if ev_type == "operations_task_progress":
                        for entry in progress.operation_step(chunk["task_id"], chunk["step"], chunk):
                            yield progress_event(entry)
                        labels = {"competitors": "竞品分析", "keywords": "关键词调研",
                                  "reviews": "评论分析", "listing": "生成并校验 Listing"}
                        statuses = {"running": "in_progress", "completed": "complete",
                                    "failed": "cancelled", "blocked": "cancelled"}
                        if chunk["step"] in labels:
                            operations_steps[chunk["step"]] = statuses.get(chunk["status"], "pending")
                            yield sse_event("todo_update", {
                                "phase": "executing", "todos": [
                                    {"id": name, "content": labels[name], "status": operations_steps[name]}
                                    for name in labels if name in operations_steps
                                ],
                            })
                        harness_trace.append({**chunk, "timestamp": datetime.now().isoformat()})
                    elif ev_type == "operations_task_state":
                        failure = chunk.get("error")
                        detail = failure.get("message") if isinstance(failure, dict) else None
                        for entry in progress.operations(chunk["task_id"], chunk["status"], chunk.get("steps"), detail):
                            yield progress_event(entry)
                    elif ev_type == "listing_progress":
                        task_id = chunk.get("task_id")
                        scope = task_id or "/".join(namespace) or "main"
                        if entry := progress.listing(scope, chunk["stage"], chunk["attempt"], task_id=task_id):
                            yield progress_event(entry)
                        phase = "reviewing" if chunk["stage"] == "validating" else "executing"
                        label = "校验 Listing" if phase == "reviewing" else "生成 Listing"
                        yield sse_event("phase", {"phase": phase, "label": f"{label} · 第 {chunk['attempt']} 次"})
                        harness_trace.append({**chunk, "timestamp": datetime.now().isoformat()})
                    elif ev_type == "rubric_evaluation_start":
                        if entry := progress.grading(iteration=chunk.get("iteration", 0)):
                            yield progress_event(entry)
                        # Grader 在检查回答是否满足 rubric；这是质量控制阶段，不是
                        # ERP 工具调用，也不会修改订单或库存。
                        if phase != "reviewing":
                            phase = "reviewing"
                            last_phase = "reviewing"
                            yield sse_event("phase", {"phase": "reviewing", "label": "🔍 审查中"})
                            if entry := progress.phase("reviewing"):
                                yield progress_event(entry)
                    elif ev_type == "rubric_evaluation_end":
                        # 将内部评分结果转换为 UI 可消费的 review_result，同时记入
                        # 审计 trace，便于日后分析 Agent 为什么重试/结束。
                        review_data = {
                            "verdict": chunk.get("result", ""),
                            "explanation": chunk.get("explanation", ""),
                            "criteria": chunk.get("criteria", []),
                            "iteration": chunk.get("iteration", 0),
                        }
                        harness_trace.append({
                            "type": "review",
                            **review_data,
                            "timestamp": datetime.now().isoformat(),
                        })
                        if entry := progress.grading(review_data["verdict"], review_data["iteration"]):
                            yield progress_event(entry)
                        yield sse_event("review_result", review_data)
                continue

            # ===== 4. messages：驱动聊天窗口的模型与工具增量事件 =====
            if chunk_type == "messages":
                # review_router 的输出仅用于图内分支路由，不是助手文本也不是用户
                # 主动发起的工具调用，绝不能展示在聊天窗口。
                metadata = chunk[1] if isinstance(chunk, (tuple, list)) and len(chunk) > 1 else {}
                if isinstance(metadata, dict) and {"review_router", "listing_internal"}.intersection(
                    metadata.get("tags") or []
                ):
                    continue
                # chunk 格式: (message_chunk, metadata_dict)
                if isinstance(chunk, (list, tuple)) and len(chunk) >= 1:
                    token = chunk[0]
                else:
                    token = chunk

                if token is None:
                    continue

                token_type = getattr(token, "type", "")
                content = getattr(token, "content", "")
                tool_call_chunks = getattr(token, "tool_call_chunks", None)
                if not tool_call_chunks and getattr(token, "tool_calls", None):
                    tool_call_chunks = [
                        {"id": call.get("id"), "name": call["name"], "args": json.dumps(call["args"], ensure_ascii=False),
                         "index": index}
                        for index, call in enumerate(token.tool_calls)
                    ]

                # 工具调用参数会分多个 chunk 到达。先通知前端“正在查 ERP”，用户
                # 不必等到工具完成才知道系统正在做什么。
                if tool_call_chunks:
                    # 首次收到工具调用时结束 thinking 状态
                    if not thinking_emitted:
                        yield sse_event("thinking", {"status": "end"})
                        thinking_emitted = True
                    for tc in tool_call_chunks:
                        if isinstance(tc, dict):
                            key = (namespace, tc.get("index"))
                            call_id = tc.get("id")
                            if tc.get("name") and (call_id is None or call_id not in calls_by_id):
                                call_id = call_id or str(uuid.uuid4())
                                call = {
                                    "id": call_id,
                                    "name": tc["name"],
                                    "args": "",
                                    "status": "running",
                                }
                                tool_calls_buffer.append(call)
                                calls_by_id[call_id] = call
                                yield sse_event("tool_start", {
                                    "name": tc["name"],
                                    "id": call_id,
                                })
                            if call_id:
                                streaming_call_ids[key] = call_id
                            else:
                                call_id = streaming_call_ids.get(key)
                            if call_id in calls_by_id and tc.get("args"):
                                calls_by_id[call_id]["args"] += tc["args"]
                                yield sse_event("tool_args", {"id": call_id, "args": tc["args"]})
                            call = calls_by_id.get(call_id)
                            if call and (entry := progress.tool(call_id, call["name"], call["args"])):
                                yield progress_event(entry)
                    continue

                # ToolMessage 是工具实际执行后的结果。例如 MCP 调 ERP 查询库存。
                # API 层只转发摘要用于展示，不会在这里重复执行工具或改写业务结果。
                if token_type == "tool":
                    tool_name = getattr(token, "name", "unknown")
                    call_id = getattr(token, "tool_call_id", "")
                    tool_content = content if isinstance(content, str) else str(content)
                    call = calls_by_id.get(call_id)
                    failed = getattr(token, "status", "") == "error"
                    changes = list(progress.tool_result(
                        call_id, tool_name, call["args"] if call else "", content, failed=failed,
                        scope="/".join(namespace) or "main",
                        parent_task_id=metadata.get("lc_subagent_tool_call_id") if isinstance(metadata, dict) else None,
                    ))
                    failed = failed or any(
                        entry["status"] == "failed" and entry["id"] in {f"delegation:{call_id}", f"tool:{call_id}"}
                        for entry in changes
                    )
                    tool_status = "error" if failed else "done"
                    if call is not None:
                        call.update(result=tool_content[:1000], status=tool_status)
                    for entry in changes:
                        yield progress_event(entry)

                    # 检测 TODO 工具调用，发射任务列表更新事件
                    if "todo" in tool_name.lower() or "task" in tool_name.lower():
                        try:
                            # 尝试从工具参数中提取 todo 列表
                            todo_args = call["args"] if call is not None else None
                            if todo_args:
                                yield sse_event("todo_update", {
                                    "tool": tool_name,
                                    "args": todo_args[:2000],
                                    "result": tool_content[:500],
                                })
                        except Exception:
                            pass

                    yield sse_event("tool_result", {
                        "id": call_id,
                        "name": tool_name,
                        "content": tool_content[:2000],
                        "status": tool_status,
                    })
                    yield sse_event("tool_end", {
                        "id": call_id,
                        "status": tool_status,
                    })
                    continue

                # 仅把自然语言文本作为 token 发送。工具 JSON 参数已单独以事件输出，
                # 避免把内部参数直接混进用户可读回答。
                if content and isinstance(content, str) and not namespace:
                    # 首次收到 token 时结束 thinking
                    if not thinking_emitted:
                        yield sse_event("thinking", {"status": "end"})
                        thinking_emitted = True
                    if needs_resume_separator:
                        content = "\n\n" + content
                        needs_resume_separator = False
                    assistant_content += content

                    yield sse_event("token", {"content": content, "source": "main"})

        # ===== 5. 图自然结束：落库并通知前端本轮已完成 =====
        if progress.entries and (entry := progress.phase("result", status="completed")):
            yield progress_event(entry)
        for entry in progress.finish("completed"):
            yield progress_event(entry)
        await save_messages()
        await save_run("completed")

        # 标题只服务于历史会话列表，不参与 Agent 推理。这里使用用户首句的摘要，
        # 避免额外再调用一次模型专门生成标题。
        if message:
            title = message[:20] + "..." if len(message) > 20 else message
            await agent_loader.save_conversation(thread_id, user_id, title)

        yield sse_event("done", {"thread_id": thread_id, "interrupted": False})

    except (asyncio.CancelledError, GeneratorExit):
        if history_loaded and not saved:
            if not paused:
                progress.phase("executing", status="interrupted", detail="连接已中断")
                list(progress.finish("interrupted"))
            with anyio.CancelScope(shield=True):
                await persist_partial()
                await save_run("interrupted")
        raise
    except Exception as e:
        # SSE 已开始后不能再返回 HTTP 500，因此将失败编码为 error 事件交给前端。
        # 同时记录完整堆栈，前端只收到截断后的信息以避免泄漏内部细节。
        web_logger.error(f"Stream error for thread {thread_id}: {type(e).__name__}", exc_info=True)
        if entry := progress.phase("executing", status="failed", detail="执行出错"):
            yield progress_event(entry)
        for entry in progress.finish("failed"):
            yield progress_event(entry)
        await persist_partial()
        await save_run("failed")
        yield sse_event("error", {"message": "服务内部错误，请重试"})
        yield sse_event("done", {"thread_id": thread_id, "interrupted": False})
    finally:
        # 无论正常完成、命中中断 return，还是发生异常，都要清理 ContextVar、
        # 归还沙箱租约并释放用户锁。遗漏任一步都可能让后续消息永久排队。
        reset_runtime(runtime_tokens)
        reset_sandbox(sandbox_token)
        if lease_acquired:
            sandbox_manager.release_lease(user_id)
        session.run_lock.release()


@router.post("/stream")
async def chat_stream(request: ChatRequest, user_id: CurrentUser):
    """接收一条新消息，并返回持续输出的 SSE 响应。

    这是前端发送普通聊天内容时调用的入口。函数本身不等待 Agent 完成；它先
    返回 ``StreamingResponse``，随后 FastAPI 一边运行生成器一边把 token、工具
    进度和最终状态推给浏览器，因此长时间 ERP 查询不会让页面看起来“卡死”。

    这里先记录会话归属十分重要：若 Agent 在首轮请求中断于订单审批，后续
    ``/resume`` 仍需知道应恢复哪位用户的沙箱和 AgentSession。
    """
    await agent_loader.initialize()

    # 前端可传已有 thread_id 继续对话；未传时后端创建新会话 ID。
    thread_id = request.thread_id or agent_loader.generate_thread_id()
    if not await agent_loader.claim_conversation(thread_id, user_id):
        raise HTTPException(404, "未找到会话")

    # 在流开始时就记录归属，确保在中断后 resume 能找到同一个用户沙箱。
    # 同时拒绝其他用户借猜测到的 thread_id 读取/推进别人的业务会话。
    title = request.message[:20] + "..." if len(request.message) > 20 else request.message
    await agent_loader.save_conversation(thread_id, user_id, title)

    return StreamingResponse(
        stream_chat_response(
            message=request.message,
            thread_id=thread_id,
            user_id=user_id,
            username=request.username,
        ),
        media_type="text/event-stream",
        headers={
            # 禁止代理缓冲 SSE；若 Nginx/浏览器缓存整个响应，用户将失去逐 token
            # 的实时体验，只会在最后一次性看到回答。
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{thread_id}/resume")
async def chat_resume(thread_id: str, request: ResumeRequest, user_id: CurrentUser):
    """提交人工审批或补充字段，并恢复已暂停的 Agent 图。

    常见业务路径是：Agent 提取到采购意图 → 发现收货地址缺失，或准备提交采购单
    → 通过 ``interrupt`` 暂停 → 前端展示表单 → 用户提交 ``resume`` 数据 → 本端点
    使用相同 ``thread_id`` 和用户会话继续执行。它不是一次新的提问。
    """
    await require_owned_thread(thread_id, user_id)
    await agent_loader.initialize()

    return StreamingResponse(
        stream_chat_response(
            message="",
            thread_id=thread_id,
            user_id=user_id,
            resume_data=request.resume,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{thread_id}/state")
async def chat_state(thread_id: str, user_id: CurrentUser):
    """查询图是否停在人工介入节点。

    前端刷新或重新进入会话时可调用此接口：``interrupted=True`` 代表应恢复展示
    审批/补充信息组件，而不是仅显示普通的输入框。状态来自 LangGraph checkpoint，
    不是根据聊天文字猜测得到的。
    """
    await require_owned_thread(thread_id, user_id)
    await agent_loader.initialize()
    session = await agent_loader.get_session(user_id)
    config = agent_loader.create_config(thread_id, user_id)
    try:
        state = await session.agent.aget_state(config)
        interrupts = [interrupt_payload(item) for item in getattr(state, "interrupts", ())]
        return {"thread_id": thread_id, "interrupted": bool(interrupts),
                "interrupt_data": next((item for item in interrupts if item), None)}
    except Exception:
        return {"thread_id": thread_id, "interrupted": False}


@router.get("/{thread_id}/history")
async def chat_history(thread_id: str, user_id: CurrentUser):
    """返回供聊天界面回放的展示消息。

    这份记录与 LangGraph 的 checkpoint 有意分离：前者包含适合 UI 的 role、文本、
    工具卡片；后者保存 Agent 推理/恢复所需的完整状态。分离后可以调整前端展示而
    不破坏仍在等待审批的工作流。
    """
    await require_owned_thread(thread_id, user_id)
    messages = await agent_loader.get_display_messages(thread_id)
    return {"thread_id": thread_id, "messages": messages}


@router.get("/{thread_id}/runs")
async def chat_runs(thread_id: str, user_id: CurrentUser):
    await require_owned_thread(thread_id, user_id)
    return {"runs": await agent_loader.get_harness_traces(thread_id)}
