"""为每一次 Agent 请求保存“只在本次请求有效”的运行时信息。

为什么需要这个模块？
------------------

项目中的 LangChain 工具通常在 Agent 初始化时创建，并被同一个 ``Agent`` 实例
重复使用。因此工具函数不能在创建时把某一位用户的 ``user_id`` 或数据库 Store
写死到全局变量/闭包中；否则用户 A 和用户 B 同时聊天时，后发请求会覆盖先发请求
的数据，严重时会访问到对方的沙箱或会话记录。

这里使用 Python 标准库的 :class:`contextvars.ContextVar` 解决该问题。可以把它理解
为异步程序里的“请求专属全局变量”：代码调用链的深处（例如一个工具函数）不必把
``user_id`` 作为参数层层传递，仍可读取当前请求绑定的用户和 Store；不同的 asyncio
任务各自看到自己的值，不会互相串扰。

典型生命周期（由 ``api_view/api/chat.py`` 管理）：

1. 请求开始后调用 :func:`bind_runtime`，写入当前用户和 Store；
2. Agent、子 Agent、工具在同一异步调用链中读取当前用户、Store 和共享请求状态；
3. 无论流程正常结束、人工审批中断或抛异常，都在 ``finally`` 中调用
   :func:`reset_runtime`，恢复绑定前的值。

这些数据只用于本次请求。会话历史和业务结果由各自的持久化层保存。
"""
from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any


@dataclass
class ListingRevision:
    previous_draft_id: str
    marketplace: str
    sku: str
    delegated: bool = False
    generation_started: bool = False
    draft_id: str | None = None
    review_call_id: str | None = None
    review_started: bool = False

    def duplicate_result(self) -> dict:
        if self.draft_id:
            return {"error": "REVISION_ALREADY_GENERATED", "draft_id": self.draft_id,
                    "message": "修订草稿已生成，请审核此草稿。"}
        return {"error": "REVISION_ALREADY_DISPATCHED", "previous_draft_id": self.previous_draft_id,
                "message": "本轮已委派此修订，请使用本次工具结果。若生成失败，可在下一条消息中重试。"}


@dataclass
class RequestState:
    """子任务共享同一请求中的可变状态，父任务无需重新获取 ContextVar。"""

    listing_revision: ListingRevision | None = None


# ContextVar 声明本身是全局对象，但它保存的“值”是每个异步任务各自独立的。
# default 是兜底值：例如单元测试直接调用工具而没有先 bind_runtime 时，仍能得到
# 一个可预测的用户 ID，而不是立刻触发 LookupError。
_current_user_id: ContextVar[str] = ContextVar(
    "erp_agent_current_user_id", default="default_user"
)

# Store 的具体实现由调用方决定（当前项目通常是 MongoDB 相关对象），所以使用 Any。
# ``None`` 表示本次执行没有可用的 Store，例如某些独立测试或纯内存运行场景。
_current_store: ContextVar[Any | None] = ContextVar(
    "erp_agent_current_store", default=None
)
_request_state: ContextVar[RequestState | None] = ContextVar("agent_request_state", default=None)
RuntimeTokens = tuple[Token[str], Token[Any | None], Token[RequestState | None]]


def bind_runtime(user_id: str, store: Any | None) -> RuntimeTokens:
    """为当前异步请求绑定用户标识、Store，并建立请求状态。

    ``ContextVar.set()`` 不仅设置新值，还会返回一个 :class:`Token`。Token 像一张
    “现场恢复券”，记录设置之前的值；调用方必须把它保存下来，并在结束时交给
    :func:`reset_runtime`。这样即使存在嵌套调用，也能精确恢复到外层上下文，而不是
    粗暴地写回默认值。

    参数:
        user_id: 当前发起聊天请求的用户 ID，用于隔离沙箱、会话等资源。
        store: 当前请求可使用的持久化 Store；允许为 ``None``。

    返回:
        三个 Token 的元组，分别对应用户 ID、Store 和请求状态。它们只应在同一执行上下文
        中用于恢复，调用者一般放在 ``try/finally`` 中处理。
    """
    user_token = _current_user_id.set(user_id)
    store_token = _current_store.set(store)
    state_token = _request_state.set(RequestState())
    return user_token, store_token, state_token


def reset_runtime(tokens: RuntimeTokens) -> None:
    """使用 :func:`bind_runtime` 返回的 Token 恢复调用前的上下文。

    这一步不是可选的清理工作。Web 服务会长期复用事件循环和 Agent 实例；若遗漏
    reset，下一次请求中的工具可能继续读取到前一位用户的 Store 或 user_id。
    因此上层应始终采用如下结构：

    .. code-block:: python

       tokens = bind_runtime(user_id, store)
       try:
           await run_agent()
       finally:
           reset_runtime(tokens)

    参数:
        tokens: 同一次 :func:`bind_runtime` 调用返回的 Token 元组。
    """
    user_token, store_token, state_token = tokens
    _current_user_id.reset(user_token)
    _current_store.reset(store_token)
    _request_state.reset(state_token)


def get_request_state() -> RequestState | None:
    return _request_state.get()


def get_current_user_id() -> str:
    """返回当前异步请求绑定的用户 ID。

    工具代码可调用此函数来选择正确的用户沙箱或数据范围，而无须在每一层函数签名
    中重复添加 ``user_id`` 参数。若调用方没有绑定上下文，则返回 ``default_user``。
    """
    return _current_user_id.get()


def get_current_store() -> Any | None:
    """返回当前异步请求绑定的 Store，未绑定时返回 ``None``。

    调用方需要自行处理 ``None``，例如给出明确错误或跳过依赖持久化的功能；不能
    假设所有测试、脚本和后台任务都会从 Web 聊天入口进入。
    """
    return _current_store.get()
