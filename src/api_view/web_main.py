"""
FastAPI 应用入口
CORS 全开、路由注册、startup/shutdown 事件
"""
import sys
import os
import asyncio
from contextlib import asynccontextmanager, suppress

# 确保项目根目录在 path 中
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pymysql.err import OperationalError

from .api.chat import router as chat_router
from .api.history import router as history_router
from .api.ecommerce import router as ecommerce_router, rag_router
from .api.market import router as market_router
from .api.amazon_simulator import router as amazon_simulator_router
from .api.publications import router as publications_router
from .api.operations import router as operations_router
from .api.store_knowledge import router as store_knowledge_router
from ..ecommerce.operations.sync import worker as sync_reports
from ..ecommerce.operations.workflow import worker as operations_worker
from ..ecommerce.operations.approval_graph import close as close_approval_graph
from .api.tasks import router as tasks_router
from .auth import CurrentUser, router as auth_router
from .web_config import close_mongo_client
from ..agent.artifacts import download_directory, valid_filename
from ..agent.log_utils import web_logger
from ..agent.backends.sandbox_manager import sandbox_manager
from ..agent.config import SANDBOX_MAINTENANCE_INTERVAL_SECONDS
from ..ecommerce.publications import run_publications
from ..ecommerce.tasks import run_task_queue
from ..ecommerce.rag.config import RagError
from ..ecommerce.rag.service import run_ingestion
from ..mcp_server.operations_http import app as operations_mcp


async def _sandbox_maintenance(stop_event: asyncio.Event) -> None:
    """后台补齐预热池、回收空闲容器。

    主请求中的 HealthMiddleware 才负责“重建 + Proxy 热替换 + 文件回填”；此处
    绝不直接调用 ``health_check_all``，否则 Agent 仍会持有旧后端引用。
    """
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=SANDBOX_MAINTENANCE_INTERVAL_SECONDS
            )
        except TimeoutError:
            try:
                await asyncio.to_thread(sandbox_manager.maintain)
            except Exception as exc:
                web_logger.warning(f"Sandbox maintenance iteration failed: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    web_logger.info("Starting Ecommerce Agent Web Server...")
    stop_event = asyncio.Event()
    maintenance_task = None
    report_worker = None
    inspection_worker = None
    task_worker = None
    publish_worker = None
    rag_worker = None
    try:
        # 预热失败不阻止 Web 服务启动。没有可用沙箱时文件工具使用会话状态。
        sandbox_manager.start()
        await asyncio.to_thread(sandbox_manager.maintain)
        maintenance_task = asyncio.create_task(
            _sandbox_maintenance(stop_event), name="sandbox-maintenance"
        )
        report_worker = asyncio.create_task(sync_reports(stop_event), name="read-only-reports")
        inspection_worker = asyncio.create_task(operations_worker(stop_event), name="operations-inspections")
        publish_worker = asyncio.create_task(run_publications(stop_event), name="publication-queue")
        task_worker = asyncio.create_task(run_task_queue(stop_event), name="operations-task-queue")
        if os.getenv("RAG_EMBEDDED_WORKER", "").lower() in {"true", "1"}:
            rag_worker = asyncio.create_task(run_ingestion(stop_event), name="rag-ingestion-worker")
        async with operations_mcp.lifespan(operations_mcp):
            yield
    finally:
        web_logger.info("Shutting down Ecommerce Agent Web Server...")
        stop_event.set()
        try:
            for background in (report_worker, inspection_worker, rag_worker, task_worker, publish_worker):
                if background is not None:
                    background.cancel()
                    with suppress(asyncio.CancelledError):
                        await background
            if maintenance_task is not None:
                await maintenance_task
        finally:
            await asyncio.to_thread(sandbox_manager.shutdown)
            await asyncio.to_thread(close_approval_graph)
            await close_mongo_client()
            from ..agent.observability import shutdown
            await shutdown()


app = FastAPI(
    title="跨境电商智能运营平台",
    description="电商市场研究、产品知识库与 Listing 工作流 API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv(
        "WEB_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",") if origin.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册路由
app.include_router(chat_router)
app.include_router(history_router)
app.include_router(ecommerce_router)
app.include_router(rag_router)
app.include_router(auth_router)
app.include_router(market_router)
app.include_router(amazon_simulator_router)
app.include_router(tasks_router)
app.include_router(operations_router)
app.include_router(store_knowledge_router)
app.mount("/api/v1/mcp",operations_mcp)
app.include_router(publications_router)


@app.exception_handler(RagError)
@app.exception_handler(OperationalError)
async def rag_unavailable(request, exc):
    code = str(exc) if isinstance(exc, RagError) else "RAG_MYSQL_UNAVAILABLE"
    return JSONResponse(status_code=503, content={"detail": f"知识库服务暂不可用（{code}）"})


@app.get("/api/download/{filename}")
async def download_file(filename: str, user_id: CurrentUser):
    """提供生成文件（图表PNG等）的HTTP下载"""
    if not valid_filename(filename):
        raise HTTPException(404, "未找到文件")
    directory = download_directory(user_id).resolve()
    file_path = (directory / filename).resolve()
    if not file_path.is_relative_to(directory) or not file_path.is_file():
        raise HTTPException(404, "未找到文件")
    return FileResponse(
        path=str(file_path),
        filename=filename,
        media_type="application/octet-stream",
    )


@app.get("/")
async def root():
    return {"message": "跨境电商智能运营平台 API", "version": "1.0.0"}


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
