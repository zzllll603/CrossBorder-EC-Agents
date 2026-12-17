"""Run a cross-border acceptance case against the HTTP API and real model."""
import argparse
import asyncio
from contextlib import asynccontextmanager, suppress
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx


class SmokeFailure(RuntimeError):
    pass


def check(condition, message):
    if not condition:
        raise SmokeFailure(message)


async def call(client, method, path, expected=200, **kwargs):
    response = await client.request(method, path, **kwargs)
    if response.status_code != expected:
        raise SmokeFailure(f"{method} {path}: HTTP {response.status_code}, expected {expected}")
    return response.json() if response.content else None


async def wait_task(client, task_path, status, seconds):
    try:
        async with asyncio.timeout(seconds):
            while True:
                task = await call(client, "GET", task_path)
                if task["status"] == status:
                    return task
                if task["status"] not in {"queued", "running"}:
                    raise SmokeFailure(f"Unexpected task status {task['status']}: {task.get('error') or task['steps']}")
                await asyncio.sleep(0.5)
    except TimeoutError as exc:
        raise SmokeFailure(f"Timed out waiting for {status}") from exc


async def approve_through_chat(client, timeout):
    thread_id = str(uuid4())
    message = (
        "请使用 run_operations_task 创建一个示例数据任务。站点 DE，SKU WATCH-33，仅生成一个简短的德语 "
        "Listing 标题，必选词 Damenuhr，避免超出产品事实。请提交审核，调用 review_listing 后等待我批准。"
    )
    route = f"/api/chat/{thread_id}"
    async with asyncio.timeout(timeout):
        async with client.stream("POST", "/api/chat/stream", json={"message": message, "thread_id": thread_id}) as events:
            check(events.status_code == 200, f"Chat returned HTTP {events.status_code}")
            await events.aread()
    state = await call(client, "GET", f"{route}/state")
    review = state.get("interrupt_data") or {}
    check(review.get("interrupt_type") == "listing_review", "Chat did not reach Listing review")
    check("approve" in review["allowed_decisions"], "Chat Listing was not eligible for approval")
    response = await client.post(f"{route}/resume", json={
        "resume": {"draft_id": review["draft_id"], "decision": "approve"},
    }, timeout=timeout)
    check(response.status_code == 200, f"Chat resume returned HTTP {response.status_code}")
    approved = (await call(client, "GET", "/api/ecommerce/listings"))["listings"]
    check(any(row["id"] == review["draft_id"] and row["content"] == review["content"] for row in approved),
          "Chat did not save the exact approved draft")
    print("Supervisor chat, LangGraph interrupt/resume and exact approved draft verified")


async def smoke(base_url, seconds, with_chat):
    suffix = uuid4().hex[:10]
    password = uuid4().hex
    tasks = "/api/ecommerce/tasks"
    knowledge = "/api/ecommerce/knowledge"
    async with httpx.AsyncClient(base_url=base_url, timeout=30, trust_env=False) as client:
        account = await call(client, "POST", "/api/auth/register", 201,
                             json={"login": f"smoke-{suffix}", "password": password})
        client.headers["Authorization"] = "Bearer " + account["token"]
        try:
            template = await call(client, "GET", "/api/ecommerce/products/template")
            await call(client, "PUT", "/api/ecommerce/products", json=template["facts"])
            document = await call(
                client, "POST", knowledge, 202,
                data={"marketplace": "DE", "kind": "product", "sku": "WATCH-33"},
                files={"file": ("watch-manual.md", b"# Armband\nDas Silikonarmband ist abnehmbar.")},
            )
            document_path = f"{knowledge}/{document['id']}"
            async def wait_index(version):
                async with asyncio.timeout(seconds):
                    while True:
                        statuses = (await call(client, "GET", document_path + "/versions"))["versions"]
                        current = next(row for row in statuses if row["version"] == version)
                        if current["status"] == "COMPLETED":
                            return
                        check(current["status"] != "FAILED", f"RAG indexing failed: {current['error_code']}")
                        await asyncio.sleep(1)

            await wait_index(document["version"])
            replacement = await call(
                client, "PUT", document_path, 202, data={"version": document["version"]},
                files={"file": ("watch-manual.md", b"# Armband\nDas Silikonarmband kann gewechselt werden.")},
            )
            await wait_index(replacement["version"])
            versions = await call(client, "GET", document_path + "/versions")
            check(len(versions["versions"]) == 2 and replacement["version"] == 2, "Document version missing")
            task = await call(client, "POST", tasks, 202, headers={"Idempotency-Key": suffix}, json={
                "marketplace": "DE", "operations": ["competitors", "keywords", "reviews", "listing"],
                "product_sku": "WATCH-33", "data_source": "demo", "required_keywords": ["Damenuhr"],
                "instructions": (
                    "Schreibe auf Deutsch. Titel: Rechteckige Damenuhr mit Silikonarmband. "
                    "Genau fünf knappe Stichpunkte zu Gehäuseform, Quarzwerk, Silikon, "
                    "abnehmbarem Armband und verdecktem Bandende. Bleibe bei diesen fünf Fakten, "
                    "ohne Zahlen, sonstige Funktionen oder Nutzungsversprechen. "
                    "Die Beschreibung besteht aus ein bis zwei kurzen, natürlichen Sätzen."
                ),
            })
            task_path = f"{tasks}/{task['id']}"
            first = await wait_task(client, task_path, "awaiting_review", seconds)
            first_draft = first["draft"]["id"]
            report = await call(client, "GET", task_path + "/report")
            check(len(report["research"]["competitors"]) == 3, "Competitor results missing")
            check(bool(report["research"]["keywords"]) and report["research"]["reviews"]["sample_size"] > 0,
                  "Research or review scope missing")
            check(any(row["citation"] == f"{document['id']}@v2#1" for row in report["listing"]["evidence"]),
                  "Current uploaded document was not cited in the Listing evidence")
            revision = await call(client, "POST", task_path + "/review", json={
                "draft_id": first_draft, "decision": "revise",
                "feedback": (
                    "Nur den Titel ändern. Neuer Titel: Damenuhr mit Silikonarmband. "
                    "Die fünf Stichpunkte und die Beschreibung unverändert lassen."
                ),
            })
            check(revision["status"] == "revision_requested", "Revision was not persisted")
            await call(client, "POST", task_path + "/retry", 202)
            revised = await wait_task(client, task_path, "awaiting_review", seconds)
            check(revised["draft"]["id"] != first_draft, "No distinct revision was saved")
            check(revised["draft"]["validation"]["passed"],
                  f"Revised synthetic draft did not pass: {revised['draft']['validation']['issues']}; "
                  f"content: {revised['draft']['content']}")
            completed = await call(client, "POST", task_path + "/review", json={
                "draft_id": revised["draft"]["id"], "decision": "approve",
            })
            check(completed["status"] == "completed", "Approval did not complete the task")
            published = (await call(client, "GET", "/api/ecommerce/listings"))["listings"]
            check(any(row["id"] == revised["draft"]["id"] and row["content"] == revised["draft"]["content"]
                      for row in published), "Approved version does not equal the reviewed draft")
            print("Verified upload/versioning, research, Listing generation, revision and approval")
            if with_chat:
                await approve_through_chat(client, seconds)
        finally:
            await call(client, "DELETE", "/api/auth/session", 204)


@asynccontextmanager
async def isolated_service(executable: Path):
    import uvicorn
    from pymongo import AsyncMongoClient
    from unittest.mock import patch

    from src.api_view import web_config
    from src.api_view.web_main import app, sandbox_manager

    with socket.socket() as mongo_socket, socket.socket() as api_socket:
        mongo_socket.bind(("127.0.0.1", 0))
        mongo_port = mongo_socket.getsockname()[1]
        mongo_socket.close()
        api_socket.bind(("127.0.0.1", 0))
        api_socket.listen()
        uri = f"mongodb://127.0.0.1:{mongo_port}"
        with TemporaryDirectory(prefix="ecommerce-live-") as directory:
            command = [str(executable.resolve()), "--dbpath", directory, "--bind_ip", "127.0.0.1",
                       "--port", str(mongo_port), "--logpath", str(Path(directory) / "mongodb.log")]
            process = subprocess.Popen(command, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                async with AsyncMongoClient(uri, serverSelectionTimeoutMS=300) as mongo:
                    async with asyncio.timeout(12):
                        while True:
                            if process.poll() is not None:
                                raise SmokeFailure(f"MongoDB exited with code {process.returncode}")
                            try:
                                await mongo.admin.command("ping")
                                break
                            except Exception:
                                await asyncio.sleep(0.15)
                server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
                with (
                    patch.object(web_config, "MONGODB_URI", uri),
                    patch.object(web_config, "MONGODB_DB_NAME", "live_ecommerce"),
                    patch.object(sandbox_manager, "ensure_warm_pool"),
                    patch.object(sandbox_manager, "get_sandbox", side_effect=RuntimeError("isolated smoke run")),
                    patch.dict(os.environ, {"ERP_LANGFUSE_ENABLED": "false", "AUTH_ALLOW_REGISTRATION": "true",
                                            "RAG_EMBEDDED_WORKER": "true"}),
                ):
                    task = asyncio.create_task(server.serve(sockets=[api_socket]))
                    try:
                        async with asyncio.timeout(15):
                            while not server.started:
                                if task.done():
                                    raise SmokeFailure("API failed to start")
                                await asyncio.sleep(0.05)
                        yield f"http://127.0.0.1:{api_socket.getsockname()[1]}"
                    finally:
                        server.should_exit = True
                        with suppress(asyncio.CancelledError):
                            await task
            finally:
                if process.poll() is None:
                    process.terminate()
                    await asyncio.to_thread(process.wait, 10)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--mongod", type=Path, help="Start an isolated API and MongoDB with this executable")
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--with-chat", action="store_true")
    args = parser.parse_args()
    if args.mongod:
        async with isolated_service(args.mongod) as url:
            await smoke(url, args.seconds, args.with_chat)
    else:
        await smoke(args.api_url, args.seconds, args.with_chat)


if __name__ == "__main__":
    asyncio.run(main())
