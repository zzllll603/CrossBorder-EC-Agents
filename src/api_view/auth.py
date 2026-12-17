"""为 Web API 验证服务器签发的会话令牌。"""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, StringConstraints
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from .web_config import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])
bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
TOKEN_LIFETIME = timedelta(hours=12)
ATTEMPT_WINDOW = 900
PASSWORD_WORKERS = asyncio.Semaphore(4)


class AccountInput(BaseModel):
    login: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True,
                                            pattern=r"^[a-z0-9][a-z0-9_.-]{2,39}$")]
    password: str = Field(min_length=12, max_length=128)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _password_key(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=1,
                          maxmem=64 * 1024 * 1024)


def _unauthenticated(detail: str = "请登录或重新登录") -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


async def _session(credentials: Credentials) -> dict:
    if credentials is None or len(credentials.credentials) != 43:
        raise _unauthenticated()
    record = await get_db().auth_sessions.find_one({
        "_id": _digest(credentials.credentials), "expires_at": {"$gt": datetime.now(timezone.utc)},
    })
    if record is None:
        raise _unauthenticated()
    return record


async def require_user(credentials: Credentials) -> str:
    return (await _session(credentials))["user_id"]


CurrentUser = Annotated[str, Depends(require_user)]


async def _limit_attempts(db, key: str, limit: int) -> None:
    now = datetime.now(timezone.utc)
    bucket = int(now.timestamp()) // ATTEMPT_WINDOW
    expires = datetime.fromtimestamp((bucket + 1) * ATTEMPT_WINDOW, timezone.utc)
    item = await db.auth_attempts.find_one_and_update(
        {"_id": _digest(f"{bucket}:{key}")},
        {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": expires}},
        upsert=True, return_document=ReturnDocument.AFTER,
    )
    if item["count"] > limit:
        raise HTTPException(429, "尝试次数过多，请稍后重试",
                            headers={"Retry-After": str(max(1, int((expires - now).total_seconds())))})


async def _issue_session(db, account: dict, response: Response) -> dict:
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + TOKEN_LIFETIME
    await db.auth_sessions.create_index("expires_at", expireAfterSeconds=0)
    await db.auth_sessions.insert_one({
        "_id": _digest(token), "user_id": account["user_id"], "login": account["_id"],
        "expires_at": expires_at,
    })
    response.headers["Cache-Control"] = "no-store"
    return {"token": token, "login": account["_id"], "expires_at": expires_at}


@router.post("/register", status_code=201)
async def register(body: AccountInput, request: Request, response: Response):
    if os.getenv("AUTH_ALLOW_REGISTRATION", "true").strip().lower() not in {"1", "true", "yes"}:
        raise HTTPException(403, "当前工作区已关闭公开注册")
    db = get_db()
    host = request.client.host if request.client else "unknown"
    await db.auth_attempts.create_index("expires_at", expireAfterSeconds=0)
    await _limit_attempts(db, f"registration:{host}", 12)
    salt = secrets.token_bytes(16)
    async with PASSWORD_WORKERS:
        password = await asyncio.to_thread(_password_key, body.password, salt)
    account = {"_id": body.login, "user_id": secrets.token_hex(16), "password": password, "salt": salt}
    try:
        await db.auth_accounts.insert_one(account)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "该登录名已注册") from exc
    return await _issue_session(db, account, response)


@router.post("/login")
async def login(body: AccountInput, request: Request, response: Response):
    db = get_db()
    host = request.client.host if request.client else "unknown"
    await db.auth_attempts.create_index("expires_at", expireAfterSeconds=0)
    await _limit_attempts(db, f"login-ip:{host}", 80)
    await _limit_attempts(db, f"login:{host}:{body.login}", 12)
    account = await db.auth_accounts.find_one({"_id": body.login})
    salt = account["salt"] if account else bytes(16)
    async with PASSWORD_WORKERS:
        candidate = await asyncio.to_thread(_password_key, body.password, salt)
    if not hmac.compare_digest(candidate, account["password"] if account else bytes(len(candidate))) or not account:
        raise _unauthenticated("登录名或密码错误")
    return await _issue_session(db, account, response)


@router.get("/me")
async def me(record: Annotated[dict, Depends(_session)], response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"login": record["login"], "expires_at": record["expires_at"]}


@router.delete("/session", status_code=204)
async def logout(record: Annotated[dict, Depends(_session)]):
    await get_db().auth_sessions.delete_one({"_id": record["_id"]})
