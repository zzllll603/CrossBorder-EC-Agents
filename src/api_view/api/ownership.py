"""会话的鉴权结果与业务资源归属检查。"""
from fastapi import HTTPException

from ..agent_loader import agent_loader


async def require_owned_thread(thread_id: str, user_id: str) -> None:
    if await agent_loader.get_conversation_user_id(thread_id) != user_id:
        raise HTTPException(404, "未找到会话")
