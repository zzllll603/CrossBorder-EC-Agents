"""可选的 Langfuse 可观测性追踪，默认仅采集元数据。

默认模式记录请求耗时、状态、模型名、Token 数量和工具名称等元数据，
不记录对话正文、工具参数、ERP 查询结果或原始异常内容。

显式设置 ``ERP_LANGFUSE_CAPTURE_CONTENT=true`` 后，可额外记录请求和响应正文、
模型输入输出、工具参数和工具结果。用于关联追踪的用户和会话标识经过 HMAC 假名化。

追踪默认关闭。只有 ``ERP_LANGFUSE_ENABLED=true`` 且配置了完整 Langfuse 凭据时，
才会建立外部 Langfuse 客户端；缺少依赖、配置或网络故障都会静默降级，不应影响
正常聊天和 ERP 流程。
"""
import asyncio
import functools
import hashlib
import hmac
import json
import os
import re
import threading
import time
from contextvars import ContextVar
from langchain_core.callbacks import BaseCallbackHandler

# ContextVar 类似“协程本地变量”。同一 FastAPI 进程可以并发服务多个用户，使用普通
# 全局变量会把 A 用户的 trace 错误地写到 B 用户请求中；ContextVar 会随 async 调用链
# 自动传递并隔离当前 Trace。
_current = ContextVar('erp_trace', default=None)

# Langfuse SDK 客户端可跨请求复用。创建客户端只需要一次，因此使用线程锁保护。
_client = None
_client_lock = threading.Lock()


def capture_content_enabled() -> bool:
    """判断是否显式开启 Langfuse 完整输入输出采集。

    开启追踪后默认只采集元数据。采集对话正文和 ERP 业务数据还需单独设置
    ``ERP_LANGFUSE_CAPTURE_CONTENT=true``。
    """
    return os.getenv("ERP_LANGFUSE_CAPTURE_CONTENT", "false").lower() == "true"


def client():
    """返回惰性创建的 Langfuse 客户端；追踪关闭/配置不完整时返回 ``None``。

    调用方只需检查返回值是否存在，不需要为“本地未安装 langfuse”或“外网不可用”
    增加异常处理。这样可观测性始终是可选能力，而不是业务服务的启动依赖。
    """
    global _client
    # 默认值 false：开发者没有明确启用时，保证任何请求都不向外发送追踪数据。
    if os.getenv('ERP_LANGFUSE_ENABLED', 'false').lower() != 'true': return None
    # HMAC 密钥缺失时也不追踪，避免错误地上传真实身份标识。
    if not all(os.getenv(k) for k in ('LANGFUSE_SECRET_KEY', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_BASE_URL', 'ERP_TRACE_HASH_KEY')): return None
    with _client_lock:
        if _client is None:
            try:
                from langfuse import Langfuse
                # 某些公司网络配置了 HTTP 代理。显式 direct 时让 Langfuse 主机加入
                # NO_PROXY，避免追踪请求被错误地送给代理。
                if os.getenv('ERP_LANGFUSE_DIRECT','false').lower()=='true':
                    from urllib.parse import urlparse
                    host=urlparse(os.environ['LANGFUSE_BASE_URL']).hostname
                    if host: os.environ['NO_PROXY']=','.join(filter(None,[os.getenv('NO_PROXY',''),host]))
                # flush_at/flush_interval 让 SDK 批量异步提交，避免每个小事件都发网络请求。
                _client = Langfuse(timeout=10, flush_at=20, flush_interval=5,
                    environment=os.getenv('ERP_TRACE_ENVIRONMENT','development'),
                    release=os.getenv('ERP_TRACE_RELEASE','unversioned'))
            # 追踪初始化失败不能中断主业务；故意不把异常正文发到其它系统。
            except Exception: return None
    return _client


def pseudonym(value):
    """将真实标识转换成稳定但不可逆的短 HMAC 标识。

    同一 user/thread 每次会产生相同结果，因此 Langfuse 仍能关联同一会话；但不知道
    ``ERP_TRACE_HASH_KEY`` 的人不能从结果反推出原始 ID。
    """
    return hmac.new(os.environ['ERP_TRACE_HASH_KEY'].encode(), str(value).encode(), hashlib.sha256).hexdigest()[:32]


class Trace:
    """代表一次 ``stream_chat_response`` 请求的根追踪对象。

    Langfuse 中一棵追踪树以 ``erp.request`` 为根，下面可有 agent.step、model.call、
    tool.inventory_warning 等 Span/Generation。即使 Langfuse 未启用，本对象仍会创建，
    但所有外部写入都会成为无操作。
    """
    def __init__(self, user, thread, resume=False, request_input=None):
        self.client = client()
        self.root = None
        # 完整输入输出模式使用 Langfuse 官方的 LangChain 回调，
        # 与默认使用的仅元数据回调分开。
        self.content_callback = None
        self._captured_tokens: list[str] = []
        # 仅对显式传入去重键的同名事件去重，保留未设置去重键的多次计时记录。
        self._event_keys: set[tuple[str, str]] = set()
        # perf_counter 只用于计算耗时，单调递增，不受系统时间校准影响。
        self.started = time.perf_counter()
        self.first_token = False
        if self.client:
            try:
                from langfuse import propagate_attributes
                # 不传真实 user/thread，只传伪匿名标识。
                identity={'user_id':pseudonym(user),'session_id':pseudonym(thread)}
                with propagate_attributes(**identity):
                    self.root = self.client.start_observation(
                        name='erp.request',
                        as_type='span',
                        input=request_input if capture_content_enabled() else None,
                    )
                self.root.update(metadata={
                    **identity,
                    'resume': bool(resume),
                    'content_policy': 'full_io' if capture_content_enabled() else 'metadata_only',
                })
                if capture_content_enabled():
                    # 官方回调识别 LangChain 的消息、模型生成结果和工具对象，
                    # 为调用链、模型和工具创建子观测记录，并写入实际输入输出。
                    from langfuse.langchain import CallbackHandler
                    self.content_callback = CallbackHandler(
                        trace_context={
                            'trace_id': self.root.trace_id,
                            'parent_span_id': self.root.id,
                        }
                    )
            except Exception: self.root = None
        # 后续 traced_config 会把该 callback 注入 LangGraph，自动收到模型/工具生命周期事件。
        self.callback = MetadataCallback(self)

    def start(self, name, parent=None, generation=False, event_input=None, event_output=None):
        """直接从父观测对象创建子节点，避免被 Langfuse 标记为根节点。"""
        if not self.root: return None
        try:
            parent_observation = parent or self.root
            return parent_observation.start_observation(
                name=name,
                as_type='generation' if generation else 'span',
                input=event_input if capture_content_enabled() else None,
                output=event_output if capture_content_enabled() else None,
            )
        except Exception: return None

    def graph_parent(self):
        """根据回调的运行 ID 定位当前 LangGraph 节点对应的观测记录。

        运行 ID 来自当前节点的运行配置。即使回调的 OpenTelemetry 上下文
        位于另一个任务，也可以用此 ID 查找对应的父观测节点。
        """
        if self.root is None:
            return None
        try:
            from langgraph.config import get_config

            run_id = getattr(get_config().get("callbacks"), "parent_run_id", None)
        except RuntimeError:
            return None
        if self.content_callback is not None:
            # Langfuse 5.0.4 在内部保存运行 ID 与观测节点的映射。
            # 如果 SDK 更新后无法找到映射，事件会回退到请求根节点下。
            parent = getattr(self.content_callback, "_runs", {}).get(run_id)
        else:
            with self.callback.lock:
                parent = self.callback.spans.get(run_id)
        if parent is not None and parent.trace_id == self.root.trace_id:
            return parent
        return None

    def event(self, name, *, parent=None, event_input=None, event_output=None, dedupe_key=None, **numbers):
        """记录瞬时事件，如首 Token 到达、锁等待、HITL 中断。

        附加元数据仅保留整数、浮点数和布尔值。显式传入的事件输入输出
        由完整内容采集开关单独控制。
        """
        if dedupe_key is not None:
            event_key = (name, str(dedupe_key))
            if event_key in self._event_keys:
                return
            self._event_keys.add(event_key)

        span = self.start(name, parent=parent, event_input=event_input, event_output=event_output)
        if span:
            try:
                span.update(metadata={k:v for k,v in numbers.items() if isinstance(v,(int,float,bool))})
                span.end()
            except Exception: pass

    def finish(self, status):
        """关闭所有遗留子 Span，并在根 Span 记录最终状态和总耗时。"""
        self.callback.close()
        if self.root:
            try:
                values = {'metadata': {'status': status, 'duration_ms': (time.perf_counter()-self.started)*1000}}
                if capture_content_enabled() and self._captured_tokens:
                    # 汇总推送给浏览器的文本。各次模型和工具调用的输入输出
                    # 分别由内容回调记录。
                    values['output'] = {'assistant_message': ''.join(self._captured_tokens)}
                self.root.update(**values)
                self.root.end()
            except Exception: pass

    def capture_sse(self, chunk: str) -> None:
        """从 token 类型的 SSE 事件中收集用户可见的回复文本。"""
        if not capture_content_enabled() or not chunk.startswith('event: token\n'):
            return
        try:
            payload = json.loads(chunk.split('data: ', 1)[1])
            content = payload.get('content') if isinstance(payload, dict) else None
            if isinstance(content, str):
                self._captured_tokens.append(content)
        except (IndexError, ValueError, TypeError):
            # 追踪数据解析失败时，仍继续发送原始 SSE 响应。
            pass


def event(name, *, event_input=None, event_output=None, dedupe_key=None, **numbers):
    """向当前请求的 Trace 写入瞬时事件，默认只记录元数据。

    业务代码无需显式传递 trace 对象：ContextVar 会找到 ``@traced_stream`` 为当前
    请求设置的 Trace；在普通脚本或禁用追踪的情形下，这个函数安全地什么也不做。
    """
    trace = _current.get()
    if trace:
        trace.event(
            name,
            parent=trace.graph_parent(),
            event_input=event_input,
            event_output=event_output,
            dedupe_key=dedupe_key,
            **numbers,
        )


def measured(name):
    """为同步内部函数添加耗时和成功状态，但不记录参数或异常正文。

    使用示例：``@measured("skills.sync")``。被装饰函数原有的返回值和异常保持不变；
    该装饰器只是在成功/失败时额外写入一条数字元数据事件。
    """
    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            start=time.perf_counter()
            try:
                result=fn(*args, **kwargs)
            except BaseException:
                event(
                    name,
                    event_input={'operation': name},
                    event_output={'success': False},
                    success=False,
                    duration_ms=(time.perf_counter()-start)*1000,
                )
                raise
            event(
                name,
                event_input={'operation': name},
                event_output={'success': True},
                success=True,
                duration_ms=(time.perf_counter()-start)*1000,
            )
            return result
        return wrapped
    return decorate


class MetadataCallback(BaseCallbackHandler):
    """接收 LangChain 生命周期回调，并转换为安全的 Langfuse 子 Span。

    LangChain 本身会把 ``messages``、``inputs``、``prompts``、``input_str``、``output``
    和 ``error`` 传到回调参数中。本类有意不读取或转发这些载荷；只读取回调类别、
    受控工具名、模型名、Token 用量以及成功/失败布尔值。
    """
    run_inline = True
    def __init__(self, trace):
        self.trace=trace
        # run_id -> Langfuse span。LangChain 的同一调用链可能嵌套多个模型/工具调用。
        self.spans={}
        # 回调可能由不同线程触发，保护 spans 字典的读写。
        self.lock=threading.RLock()
    def begin(self, run_id, parent_run_id, name, generation=False):
        """收到开始回调时创建子 Span，并按 parent_run_id 形成调用树。"""
        with self.lock:
            self.spans[run_id]=self.trace.start(name, self.spans.get(parent_run_id), generation)
    def end(self, run_id, failed=False, usage=None, model=None):
        """收到结束回调时只写安全元数据，然后关闭对应 Span。"""
        with self.lock: span=self.spans.pop(run_id,None)
        if span:
            try:
                values={'metadata':{'failed':failed}}
                if usage:
                    # 只复制整数 Token 用量；不复制 LangChain 的完整 response/message。
                    values['usage_details']={dest:int(usage[k]) for k,dest in [('input_tokens','input'),('output_tokens','output'),('total_tokens','total')] if isinstance(usage.get(k),int)}
                # 模型名再做白名单校验，避免提供方返回异常文本时被写入遥测。
                if model and re.fullmatch(r'[a-zA-Z0-9._:/-]{1,80}',model): values['model']=model
                span.update(**values);span.end()
            except Exception: pass
    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kw):
        # 不读取 inputs，其中可能有完整对话和 ERP 数据。
        self.begin(run_id,parent_run_id,'agent.step')
    def on_chain_end(self, outputs, *, run_id, **kw): self.end(run_id)
    def on_chain_error(self, error, *, run_id, **kw): self.end(run_id,True)
    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, tags=None, **kw):
        # 不读取 messages。review_router 只按 tag 区分，方便分析主模型与路由模型成本。
        self.begin(run_id,parent_run_id,'model.router' if 'review_router' in (tags or []) else 'model.call',True)
    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None, **kw): self.begin(run_id,parent_run_id,'model.call',True)
    def on_llm_end(self, response, *, run_id, **kw):
        usage=None;model=None
        for row in response.generations:
            for g in row:
                usage=getattr(getattr(g,'message',None),'usage_metadata',None) or usage
                model=(getattr(getattr(g,'message',None),'response_metadata',{}) or {}).get('model_name') or model
        self.end(run_id,usage=usage,model=model)
    def on_llm_error(self, error, *, run_id, **kw): self.end(run_id,True)
    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kw):
        # 不读取 input_str（它含工具参数）。工具名也不能完全信任：只导出本项目拥有的
        # 固定名称/固定前缀，第三方插件名统一记为 other。
        name=(serialized or {}).get('name','')
        allowed={'task','read_memory','remember','list_skills','read_skill','read_skill_resource','request_order_info'}
        if name not in allowed and not (name.startswith(('part_','supplier_','inventory_','order_')) and name.replace('_','').isascii() and name.replace('_','').isalnum()): name='other'
        self.begin(run_id,parent_run_id,'tool.'+name)
    def on_tool_end(self, output, *, run_id, **kw):
        import json
        failed=getattr(output,'status',None)=='error'
        try:
            # 只解析 code 判断成败，不将 content 本身写入 Langfuse。
            data=json.loads(getattr(output,'content',output))
            if isinstance(data,dict) and isinstance(data.get('code'),int):failed |= data['code']>=400
        except (ValueError,TypeError):pass
        self.end(run_id, failed)
    def on_tool_error(self, error, *, run_id, **kw): self.end(run_id,True)
    def close(self):
        """请求意外结束时，关闭尚未收到 end 回调的 Span 并标记为失败。"""
        for run_id in list(self.spans): self.end(run_id,True)


def traced_stream(fn):
    """装饰一个异步 SSE 生成器，为每次网页请求创建并结束一个 Trace。

    当前只装饰 ``chat.stream_chat_response``。根据 SSE 事件类型和结束标志判断请求
    状态，记录首个可见 Token 的耗时（TTFT）和人工介入中断。开启完整内容采集时，
    还会从 token 事件中提取发送给用户的文本。
    """
    @functools.wraps(fn)
    async def wrapped(*args, **kwargs):
        import inspect
        # 从被装饰函数的具名参数取 user_id/thread_id，避免依赖调用方传参位置。
        bound=inspect.signature(fn).bind(*args,**kwargs);bound.apply_defaults()
        resume_data = bound.arguments.get('resume_data')
        request_input = (
            {'resume': resume_data}
            if resume_data is not None
            else {'message': bound.arguments.get('message', '')}
        )
        trace=Trace(
            bound.arguments['user_id'],
            bound.arguments['thread_id'],
            resume_data is not None,
            request_input=request_input,
        )
        # set() 返回 token，finally 中 reset(token) 可恢复外层上下文，避免嵌套/并发
        # 请求的 Trace 泄漏到下一条请求。
        token=_current.set(trace);status='cancelled'
        try:
            async for chunk in fn(*args,**kwargs):
                trace.capture_sse(chunk)
                # 根据事件类型和已知结束标志更新请求状态。
                if 'event: error\n' in chunk: status='failed'
                if 'event: interrupt\n' in chunk or 'event: interrupted\n' in chunk: status='interrupted'
                if 'event: interrupt\n' in chunk:
                    trace.event(
                        'hitl.interrupt',
                        event_input={'sse_event': 'interrupt'},
                        event_output={'waiting_for_human': True},
                        dedupe_key='hitl.interrupt',
                    )
                if 'event: token\n' in chunk and not trace.first_token:
                    # 首个用户可见字符到达的耗时通常比整轮总耗时更能反映交互体验。
                    trace.first_token=True;trace.event(
                        'request.first_token',
                        event_input={'stream_started': True},
                        event_output={'first_visible_token': True},
                        duration_ms=(time.perf_counter()-trace.started)*1000,
                    )
                if 'event: done\n' in chunk and status not in ('failed','interrupted'):
                    status='interrupted' if '"interrupted": true' in chunk else 'completed'
                yield chunk
        except (asyncio.CancelledError, GeneratorExit):
            status='cancelled'
            raise
        except BaseException:
            status='failed'
            raise
        finally:
            # 无论请求正常完成、浏览器取消还是产生异常，都必须关闭 Span 并恢复 ContextVar。
            trace.finish(status);_current.reset(token)
    return wrapped


def traced_config(config):
    """将当前 Trace 的安全 LangChain callback 附加到 LangGraph 运行配置。

    当追踪关闭时直接返回原配置，不改变 Agent 行为；开启后使用复制的字典而非原地
    修改，避免影响其它并发请求共用的配置对象。
    """
    trace=_current.get()
    if not trace or not trace.root: return config
    callbacks = [*config.get('callbacks', [])]
    # 完整输入输出模式只挂载官方回调，由它记录调用链、模型和工具。
    # 同时挂载仅元数据回调会导致模型和工具的观测节点重复。
    callbacks.append(trace.content_callback or trace.callback)
    return {**config,'callbacks':callbacks}


async def shutdown():
    """FastAPI 退出时尝试刷新 SDK 的批量缓冲区。

    最多等待 3 秒，避免网络异常导致服务无法退出；超时/失败时仍继续关闭服务。
    """
    if _client:
        try: await asyncio.wait_for(asyncio.to_thread(_client.flush),3)
        except Exception: pass
