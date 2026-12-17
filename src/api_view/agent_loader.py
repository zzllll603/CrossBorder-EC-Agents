"""Web 层的 Agent 生命周期管理器（``AgentLoader``）。

可以把本文件理解为 Agent Web 服务的“总管”。网页每发来一次聊天请求，并不会
重新创建一整套 Agent；它先从这里获取该用户已经创建好的 Agent Session，再把
本轮消息交给该 Session 运行。

本文件管理两类生命周期不同的对象：

* **所有用户共享的资源**：MongoDB 连接、LangGraph 的 Checkpointer 和 Store。
  这些对象只初始化一次，负责把图状态、长期记忆等持久化到 MongoDB。
* **每个用户独享的 Session**：主 Agent、该用户对应的 Docker Sandbox Proxy，以及
  一个运行锁。它们保存在 ``_sessions`` 内存字典中；Web 服务重启后会重新创建，
  但聊天记录和 LangGraph checkpoint 仍保存在 MongoDB 中。

调用关系简图：

    chat.py -> agent_loader.get_session(user_id) -> AgentSession.agent
                 |                              -> Docker/MCP/LLM 等能力
                 +-> MongoDB Store / Checkpointer（共享）

这里不保存 ERP 的 MySQL 业务数据；ERP 数据由 MCP Server 再转发给 ``src/erp_api``。
"""
import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, Optional
from datetime import datetime

from ..agent.log_utils import web_logger
from ..agent.schema import ProcurementContext
from .web_config import get_db


@dataclass
class AgentSession:
    """一个用户独享的一组运行对象。

    ``@dataclass`` 会自动生成构造方法，适合这种只承载数据的简单类。
    ``agent`` 的实际类型是 LangGraph/DeepAgents 创建的可执行图，因此这里用
    ``Any``，避免把第三方复杂泛型泄露到 Web 层。
    """

    user_id: str
    username: str
    agent: Any
    # 同一用户的两条请求不能同时运行：它们可能同时操作同一个 Docker 工作目录、
    # 同一个 thread checkpoint，或写同一份展示消息。不同用户之间则可以并发。
    run_lock: asyncio.Lock


class AgentLoader:
    """Agent 加载器单例，统一管理共享资源和用户级 Agent Session。

    “单例”表示无论代码中执行多少次 ``AgentLoader()``，最终都会拿到同一个对象。
    这样可避免每个 HTTP 请求各自建立 MongoDB 客户端、重复加载 MCP 工具、重复创建
    Docker Sandbox。
    """

    _instance: Optional['AgentLoader'] = None

    def __new__(cls):
        """在 ``__init__`` 之前控制对象创建，是实现单例的标准 Python 写法。"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        """只在第一次构造时初始化内存字段。

        之后再次执行 ``AgentLoader()`` 仍会调用 ``__init__``，所以必须通过
        ``_initialized`` 立即返回，不能重复清空已有用户 Session。
        """
        if self._initialized:
            return
        self._initialized = True
        # ``agent`` 保留为旧代码的兼容字段；新链路一律使用 ``get_session``。
        self.agent = None
        # 这三项在第一次请求到来时才惰性创建，启动 FastAPI 时无需立刻连接 MongoDB。
        self._checkpointer = None  # LangGraph 会话图状态的持久化器
        self._store = None         # 用户记忆、用户 Skill 等键值数据的持久化器
        self._mongo_client = None  # 给 MongoDBSaver 保持连接的同步 PyMongo 客户端
        self._sessions: dict[str, AgentSession] = {}
        # 两层锁解决不同层次的并发问题：
        # - _resources_lock：防止多条首请求同时创建“全局共享”MongoDB 资源；
        # - _sessions_lock：保护 _sessions / _session_build_locks 两个内存字典。
        self._resources_lock: asyncio.Lock | None = None
        self._sessions_lock: asyncio.Lock | None = None
        # 用户粒度的构建锁：用户 A、B 可并行首次建 Agent；同一用户仅建一次。
        self._session_build_locks: dict[str, asyncio.Lock] = {}
        web_logger.info("AgentLoader initialized")

    async def _ensure_resources(self):
        """按需初始化所有用户共享的 MongoDB Store / Checkpointer。

        此方法可能被多条 HTTP 请求同时调用。第一次快速检查能避免已初始化后的锁开销；
        获得锁以后还要再检查一次，原因是等待锁期间可能已有另一个请求完成了初始化。
        这称为“双重检查”，用于避免重复创建连接。
        """
        if self._store is not None:
            return

        if self._resources_lock is None:
            self._resources_lock = asyncio.Lock()

        async with self._resources_lock:
            if self._store is not None:
                return
            # PyMongo/MongoDBSaver 初始化是同步阻塞 I/O；直接在 FastAPI 的事件循环里
            # 执行会卡住其他请求，所以移到线程池中运行。
            await asyncio.to_thread(self._initialize_resources_sync)

    def _initialize_resources_sync(self):
        """执行实际的同步 MongoDB 初始化；只能由 ``to_thread`` 调用。

        ``MongoDBSaver`` 保存 LangGraph 的消息/状态 checkpoint，使会话可恢复；
        ``MongoDBStore`` 保存跨会话的用户偏好、记忆和持久化 Skill。二者使用同一个
        MongoDB 地址，但职责不同。
        """
        web_logger.info("Initializing shared Agent resources...")
        try:
            from langgraph.checkpoint.mongodb import MongoDBSaver
            from .mongodb_store import MongoDBStore
            from .web_config import MONGODB_URI, MONGODB_DB_NAME

            # 生产级存储：MongoDB 持久化
            from pymongo import MongoClient
            # 此处创建的是同步 PyMongo 客户端；前端历史接口另用 Motor 异步客户端，
            # 两套客户端不能混用，但可以连接同一个 MongoDB 实例。
            mongo_client = MongoClient(MONGODB_URI)
            self._checkpointer = MongoDBSaver(mongo_client)
            self._mongo_client = mongo_client
            self._store = MongoDBStore(
                uri=MONGODB_URI,
                db_name=MONGODB_DB_NAME,
                collection_name="langgraph_store",
            )
            web_logger.info("Shared Agent resources initialized")
        except Exception as e:
            web_logger.error(f"Failed to initialize shared Agent resources: {e}")
            raise

    async def initialize(self, user_id: str | None = None, username: str = "用户"):
        """公开的预热入口。

        只传 ``initialize()`` 时仅确保 MongoDB 资源可用；传入 ``user_id`` 时还会预先
        建好该用户 Agent。当前 ``chat_stream`` 先调用本方法初始化共享资源，真正的
        用户 Session 在流式回答开始时由 ``get_session`` 获取。
        """
        await self._ensure_resources()
        if user_id is not None:
            await self.get_session(user_id, username)

    async def get_session(self, user_id: str, username: str = "用户") -> AgentSession:
        """获取用户独享的 Agent Session；不存在时懒创建。

        为什么不全体用户共用一个 Agent？因为 Agent 内部持有用户级 Sandbox Proxy、
        中间件缓存、记忆上下文等状态；共用会导致用户 A 的工具执行或上下文污染用户 B。

        本方法有两次 ``existing`` 检查：第一次是快速读取；第二次发生在用户级建造锁
        内，防止两个同时到达的请求为同一用户各创建一个 Agent。
        """
        await self._ensure_resources()

        if self._sessions_lock is None:
            self._sessions_lock = asyncio.Lock()
        async with self._sessions_lock:
            existing = self._sessions.get(user_id)
            if existing is not None:
                return existing
            # setdefault 在 key 不存在时创建锁，存在时复用原锁。
            build_lock = self._session_build_locks.setdefault(user_id, asyncio.Lock())

        async with build_lock:
            async with self._sessions_lock:
                existing = self._sessions.get(user_id)
                if existing is not None:
                    return existing

            # 建 Agent 会加载 MCP 工具、连接 Docker、同步文件，包含同步 I/O 且耗时较长。
            # 放在线程池中可让当前 FastAPI 事件循环继续处理其他用户的请求。
            agent = await asyncio.to_thread(
                self._build_agent_for_user, user_id, username
            )
            session = AgentSession(
                user_id=user_id,
                username=username,
                agent=agent,
                run_lock=asyncio.Lock(),
            )
            async with self._sessions_lock:
                self._sessions[user_id] = session
                # 构建完成后不再需要这把临时建造锁，避免字典无限增长。
                self._session_build_locks.pop(user_id, None)
                # 兼容仍读取该字段的调试脚本。
                if user_id == "default_user":
                    self.agent = agent
            web_logger.info(f"Agent session ready for user: {user_id}")
            return session

    def _build_agent_for_user(self, user_id: str, username: str):
        """在线程池中构建一个实际可运行的 DeepAgents/LangGraph 图。

        ``ProcurementContext`` 是传给系统提示词和中间件的用户上下文；共享的
        ``checkpointer`` / ``store`` 则让这张图能保存会话状态和用户记忆。
        """
        from ..agent.main_agent import create_main_agent

        context = ProcurementContext(user_id=user_id, username=username)
        return create_main_agent(
            user_context=context,
            checkpointer=self._checkpointer,
            store=self._store,
        )

    @property
    def store(self):
        """返回共享 Store，供请求级工具和运行时上下文读取用户记忆。"""
        return self._store

    def create_config(self, thread_id: str, user_id: str = "default_user") -> dict:
        """创建传给 LangGraph 的运行配置。

        ``thread_id`` 是“一个聊天窗口”的稳定 ID，用于找到正确 checkpoint；``user_id``
        用于记忆、Skill、Sandbox 等用户隔离。它们不是 HTTP Cookie，而是本项目显式
        传给 LangGraph 的 configurable 参数。
        """
        return {
            "configurable": {
                "thread_id": thread_id,
                "user_id": user_id,
            }
        }

    def generate_thread_id(self) -> str:
        """生成不可预测的 UUID，作为新聊天窗口的 ``thread_id``。"""
        return str(uuid.uuid4())

    async def save_display_messages(self, thread_id: str, messages: list):
        """保存前端展示用的消息快照到 MongoDB。

        这里保存的是网页显示需要的简化数据（角色、文本、工具调用摘要），与
        LangGraph Checkpointer 保存的完整内部图状态不是同一份数据。``upsert=True``
        的含义是“有记录则更新，没有则创建”。
        """
        db = get_db()
        await db.display_messages.update_one(
            {"thread_id": thread_id},
            {"$set": {"messages": messages, "updated_at": datetime.now().isoformat()}},
            upsert=True,
        )

    async def get_display_messages(self, thread_id: str) -> list:
        """读取一个聊天窗口的展示消息；新会话没有文档时返回空列表。"""
        db = get_db()
        doc = await db.display_messages.find_one({"thread_id": thread_id})
        return doc.get("messages", []) if doc else []

    async def save_conversation(self, thread_id: str, user_id: str, title: str = "新对话"):
        """保存左侧历史列表所需的会话元数据。

        ``$set`` 每次都会更新标题/更新时间；``$setOnInsert`` 只在首次插入时写入
        ``created_at``，这样不会在后续聊天时错误覆盖创建时间。
        """
        db = get_db()
        await db.conversations.update_one(
            {"thread_id": thread_id, "user_id": user_id},
            {"$set": {"title": title, "updated_at": datetime.now().isoformat()},
             "$setOnInsert": {"created_at": datetime.now().isoformat()}},
            upsert=True,
        )

    async def claim_conversation(self, thread_id: str, user_id: str) -> bool:
        """原子地归属新会话，并保留旧会话的既有归属。"""
        from pymongo import ReturnDocument
        from pymongo.errors import DuplicateKeyError

        db = get_db()
        existing = await self.get_conversation_user_id(thread_id)
        if existing and existing != user_id:
            return False
        try:
            owner = await db.conversation_owners.find_one_and_update(
                {"_id": thread_id}, {"$setOnInsert": {"user_id": user_id}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            owner = await db.conversation_owners.find_one({"_id": thread_id})
        return owner is not None and owner["user_id"] == user_id

    async def get_conversations(self, user_id: str) -> list:
        """按最近更新时间倒序读取某一用户的会话列表。

        Motor 的 cursor 是异步迭代器，因此需要 ``async for``。MongoDB 的 ``_id`` 是
        ObjectId，不能直接 JSON 序列化，返回前转换为字符串。
        """
        db = get_db()
        cursor = db.conversations.find({"user_id": user_id}).sort("updated_at", -1)
        conversations = []
        async for doc in cursor:
            doc["_id"] = str(doc["_id"])
            conversations.append(doc)
        return conversations

    async def get_conversation_user_id(self, thread_id: str) -> str | None:
        """查询会话归属，供 resume/state 选择正确用户的 Agent。

        第二个参数 ``{"user_id": 1}`` 是 MongoDB projection，只读取需要的 user_id
        字段，避免取回整份会话文档。
        """
        db = get_db()
        owner = await db.conversation_owners.find_one({"_id": thread_id}, {"user_id": 1})
        if owner:
            return owner["user_id"]
        doc = await db.conversations.find_one({"thread_id": thread_id}, {"user_id": 1})
        return doc.get("user_id") if doc else None

    async def delete_conversation(self, thread_id: str):
        """删除网页历史、展示消息和 Harness 轨迹。

        注意：这里不删除 LangGraph Checkpointer 或长期记忆；它们可能仍被其他恢复或
        跨会话记忆流程使用。这是“删除网页会话记录”，不是“清除该用户所有数据”。
        """
        db = get_db()
        await db.conversations.delete_one({"thread_id": thread_id})
        await db.display_messages.delete_one({"thread_id": thread_id})
        await db.harness_traces.delete_many({"thread_id": thread_id})

    async def save_harness_trace(self, thread_id: str, trace: list, *,
                                 run_id: str, status: str, resumed: bool):
        """按执行轮次追加 Harness 轨迹。"""
        db = get_db()
        await db.harness_traces.insert_one(
            {"_id": run_id, "run_id": run_id, "thread_id": thread_id, "status": status,
             "resumed": resumed, "trace": trace, "updated_at": datetime.now().isoformat()},
        )

    async def get_harness_traces(self, thread_id: str) -> list:
        db = get_db()
        return await db.harness_traces.find(
            {"thread_id": thread_id}, {"_id": 0},
        ).sort("updated_at", -1).limit(50).to_list(50)

# 模块被导入时创建全局单例。chat.py、history.py 等模块都 import 这个变量，因此它们
# 会共享同一份内存 Session 缓存和同一组 MongoDB 持久化资源。
agent_loader = AgentLoader()
