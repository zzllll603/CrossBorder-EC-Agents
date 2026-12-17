"""Provision the RAG schema and run the independent ingestion worker."""
import argparse
import asyncio

from ...agent import env_utils  # Load workspace configuration for command-line entry points.
from ..catalog import ProductFacts
from .config import KIND_TYPES, MARKET_LOCALE
from .service import get_knowledge_service, run_ingestion


async def migrate_mongo(service, source_tenant, target_login):
    from ...api_view.web_config import close_mongo_client, get_db

    db = get_db()
    try:
        owner = await db.auth_accounts.find_one({"_id": target_login.lower()}) if target_login else None
        if target_login and not owner:
            raise RuntimeError("Target login does not exist")
        tenant = owner["user_id"] if owner else source_tenant
        products, documents, skipped = 0, 0, []
        async for row in db.ec_products.find({"user_id": source_tenant}, {"facts": 1}):
            facts = ProductFacts.model_validate(row["facts"])
            if not await asyncio.to_thread(service.metadata.product, tenant, facts.sku):
                await asyncio.to_thread(service.metadata.save_products, tenant, [facts])
            products += 1
        async for row in db.ec_knowledge.find({"user_id": source_tenant, "deleted_at": None}):
            scope = {"marketplace": row["marketplace"], "locale": MARKET_LOCALE[row["marketplace"]],
                     "sku": row.get("sku"), "doc_type": KIND_TYPES[row["kind"]][0]}
            if scope["sku"] and not await asyncio.to_thread(service.metadata.product, tenant, scope["sku"]):
                skipped.append(scope["sku"])
                continue
            await service.upload(tenant, scope, row["name"], bytes(row["original"]), "",
                                 f"legacy-v{row.get('version', 1)}")
            documents += 1
        print(f"Products checked: {products}; active documents queued or already imported: {documents}")
        if skipped:
            print("Register missing SKU records, then rerun: " + ", ".join(sorted(set(skipped))))
    finally:
        await close_mongo_client()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "worker", "check", "migrate-mongo"))
    parser.add_argument("--dashscope", action="store_true", help="Verify live provider conversations")
    parser.add_argument("--tenant", help="Source MongoDB tenant for a migration")
    parser.add_argument("--target-login", help="Optional new account login for a migration")
    args = parser.parse_args()
    service = get_knowledge_service()
    if args.command == "worker":
        await run_ingestion(asyncio.Event())
        return
    if args.command == "migrate-mongo":
        if not args.tenant:
            parser.error("migrate-mongo requires --tenant")
        await migrate_mongo(service, args.tenant, args.target_login)
        return
    if args.command == "init":
        await asyncio.to_thread(service.metadata.install)
    else:
        with service.metadata.transaction() as cursor:
            cursor.execute("SELECT id FROM rag_documents LIMIT 1")
    bucket = service.originals.settings.minio_bucket
    client = service.originals.client
    if not await asyncio.to_thread(client.bucket_exists, bucket):
        if args.command != "init":
            raise RuntimeError("MinIO bucket does not exist")
        await asyncio.to_thread(client.make_bucket, bucket)
    await asyncio.to_thread(service.index.client.list_collections, timeout=10)
    if args.dashscope:
        vector = (await service.model.embeddings(["Produktinformationen"], "query"))[0]
        await service.model.rerank("Welche Informationen sind vorhanden?",
                                   [{"text": "Produktinformationen"}], 1)
        print(f"DashScope embedding dimension {len(vector)} and GTE reranking verified")
    print("MySQL schema, MinIO bucket and Milvus connection verified")


if __name__ == "__main__":
    asyncio.run(main())
