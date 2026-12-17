
"""Evaluate the actual Milvus, DashScope and DeepSeek pipeline, with Ragas metrics."""
import argparse
import asyncio
from collections import defaultdict
import json
from math import isfinite, log2
import os
from pathlib import Path
from statistics import mean
from time import perf_counter
from uuid import uuid4

from src.agent.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL
from src.ecommerce.catalog import DEMO_FACTS
from src.ecommerce.knowledge import answer_knowledge
from src.ecommerce.rag.config import EMBEDDING_MODEL, KIND_TYPES, MARKET_LOCALE
from src.ecommerce.rag.service import get_knowledge_service
from src.ecommerce.repository import get_repository

VARIANTS = (("dense", "dense", False), ("bm25", "bm25", False),
            ("hybrid_rrf", "hybrid", False), ("hybrid_gte", "hybrid", True))
CHINESE_FIXTURES = {"de-zh", "de-water", "wrong-sku", "wrong-tenant", "wrong-market", "archived"}
CHINESE_INDEX_CASES = {"weight-zh", "multi-passage-zh", "authorize-scope"}


async def seed(tenant, data):
    rag = get_knowledge_service()
    catalog = DEMO_FACTS.model_copy(update={"sku": "WATCH-41", "case_diameter_mm": 41,
                                           "strap_width_mm": 18, "weight_g": 42, "water_resistance_atm": 5})
    for owner in (tenant, tenant + "-other"):
        await asyncio.to_thread(rag.metadata.save_products, owner, [catalog, catalog.model_copy(update={"sku": "WATCH-77"})])
    for document in data["documents"]:
        owner = tenant if document["user_id"] == "acme" else tenant + "-other"
        locale = "zh-CN" if document["id"] in CHINESE_FIXTURES else MARKET_LOCALE[document["marketplace"]]
        scope = {"marketplace": document["marketplace"], "locale": locale,
                 "sku": document.get("sku"), "doc_type": KIND_TYPES[document["kind"]][0]}
        content = "\n\n".join(f"## {row['heading']}\n{row['text']}" for row in document["chunks"])
        status = await rag.upload(owner, scope, f"{document['id']}.md", content.encode(), "", "evaluation")
        if document.get("deleted_at"):
            await asyncio.to_thread(rag.metadata.archive, owner, status["id"], status["version"])
            continue
        async with asyncio.timeout(240):
            while True:
                rows = await asyncio.to_thread(rag.metadata.versions, owner, status["id"])
                if rows[0]["status"] == "COMPLETED":
                    break
                if rows[0]["status"] == "FAILED":
                    raise RuntimeError(f"Evaluation ingestion failed for {document['id']}: {rows[0]['error_code']}")
                await asyncio.sleep(1)


def ir_metrics(rows, relevance, k):
    ranked = [relevance.get(f"{Path(row['document']).stem}#{row['chunk_index']}", 0) for row in rows]
    grades = ranked[:k]
    positive = sum(value > 0 for value in grades)
    first = next((i for i, grade in enumerate(ranked[:10], 1) if grade), 0)
    ideal = sorted(relevance.values(), reverse=True)[:k]
    dcg = lambda values: sum((2 ** grade - 1) / log2(i + 2) for i, grade in enumerate(values))
    return {
        "precision_at_k": positive / k, "recall_at_k": positive / len(relevance),
        "mrr_at_10": 1 / first if first else 0, "ndcg_at_k": dcg(grades) / dcg(ideal),
    }


def ragas_metrics():
    from instructor import Mode
    from openai import AsyncOpenAI
    from ragas.embeddings import embedding_factory
    from ragas.llms import llm_factory
    from ragas.metrics.collections import (
        AnswerRelevancy, ContextPrecision, ContextRecall, FactualCorrectness, Faithfulness,
    )

    llm = llm_factory(LLM_MODEL, client=AsyncOpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL,
                                                   timeout=30, max_retries=1),
                      mode=Mode.TOOLS, extra_body={"thinking": {"type": "disabled"}})
    embeddings = embedding_factory(
        "openai", model=EMBEDDING_MODEL,
        client=AsyncOpenAI(api_key=get_knowledge_service().model.settings.dashscope_key,
                           base_url=os.getenv("DASHSCOPE_COMPATIBLE_BASE_URL",
                                              "https://dashscope.aliyuncs.com/compatible-mode/v1"),
                           timeout=20, max_retries=1),
    )
    return {
        "faithfulness": Faithfulness(llm=llm),
        "answer_relevancy": AnswerRelevancy(llm=llm, embeddings=embeddings),
        "context_precision": ContextPrecision(llm=llm),
        "context_recall": ContextRecall(llm=llm),
        "factual_correctness": FactualCorrectness(llm=llm),
    }


async def score_ragas(metrics, question, response, contexts, reference, fact_context, semaphore):
    inputs = {
        "faithfulness": {"user_input": question, "response": response,
                         "retrieved_contexts": contexts + ([fact_context] if fact_context else [])},
        "answer_relevancy": {"user_input": question, "response": response},
        "context_precision": {"user_input": question, "reference": reference, "retrieved_contexts": contexts},
        "context_recall": {"user_input": question, "reference": reference, "retrieved_contexts": contexts},
        "factual_correctness": {"response": response, "reference": reference},
    }

    async def score(name, metric):
        try:
            async with semaphore:
                async with asyncio.timeout(100):
                    result = await metric.ascore(**inputs[name])
            value = float(result.value)
            return name, value if isfinite(value) else None, None if isfinite(value) else "NonFiniteScore"
        except Exception as exc:
            return name, None, type(exc).__name__

    results = await asyncio.gather(*(score(name, metric) for name, metric in metrics.items()))
    return {**{name: value for name, value, _ in results},
            "ragas_errors": {name: error for name, _, error in results if error}}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", action="store_true", help="Upload labeled fixture originals via the production path")
    parser.add_argument("--tenant", help="Isolated evaluation tenant ID; required unless --seed is used")
    parser.add_argument("--k", type=int, choices=range(1, 6), default=5)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not args.seed and not args.tenant:
        parser.error("--tenant is required for existing fixtures")
    tenant = args.tenant or ("rag-eval-" + uuid4().hex[:12])
    if not get_knowledge_service().model.settings.dashscope_key or not LLM_API_KEY:
        parser.error("DASHSCOPE_API_KEY and DEEPSEEK_API_KEY must be configured")
    data = json.loads(Path(__file__).with_name("fixtures.json").read_text(encoding="utf-8"))
    metrics = ragas_metrics()
    if args.seed:
        print(f"Evaluation tenant: {tenant}", flush=True)
        await seed(tenant, data)
    semaphore = asyncio.Semaphore(2)
    details = []
    repository = get_repository()
    for label, mode, rerank in VARIANTS:
        for case in data["cases"]:
            market = case["marketplace"]
            start = perf_counter()
            result = await answer_knowledge(
                repository, tenant, market, "WATCH-41", case["query"],
                locale="zh-CN" if case["id"] in CHINESE_INDEX_CASES else MARKET_LOCALE[market],
                reply_locale={"zh": "zh-CN", "de": "de-DE", "en": "en-GB"}[case["language"]],
                scope_limit=args.k, evaluation_depth=10, kinds=case["kinds"], mode=mode, rerank=rerank,
            )
            latency = 1000 * (perf_counter() - start)
            contexts = [row["text"] for row in result["matches"][:args.k]]
            factual = "\n".join(row["text"] for row in result["claims"])
            gold = {key.split("@")[0] + "#" + key.split("#")[-1]: value
                    for key, value in case["relevance"].items()}
            row = {"case": case["id"], "variant": label, "end_to_end_ms": round(latency, 2),
                   "retrieval_ms": result["retrieval_ms"], "citations": [item["citation"] for item in result["matches"]]}
            if gold:
                row.update(ir_metrics(result["matches"], gold, args.k))
                if contexts and factual:
                    product = next((item.get("facts") for item in result["citations"]
                                    if item["citation"] == "PRODUCT_CATALOG"), None)
                    row.update(await score_ragas(metrics, case["query"], factual, contexts, case["reference_claim"],
                                                 json.dumps(product, ensure_ascii=False) if product else "", semaphore))
                else:
                    row.update({name: None for name in metrics})
            else:
                row["abstention"] = float(result["insufficient_evidence"] and not result["claims"])
            details.append(row)
    collected = defaultdict(lambda: defaultdict(list))
    for row in details:
        for key, value in row.items():
            if isinstance(value, (int, float)):
                collected[row["variant"]][key].append(value)
    report = {"tenant": tenant, "k": args.k, "cases": len(data["cases"]), "variants": {
        name: {key: {"mean": round(mean(values), 4), "n": len(values)}
               for key, values in rows.items()} for name, rows in collected.items()
    }, "details": details}
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(rendered, encoding="utf-8")
    print(rendered)
    if any(row.get("ragas_errors") for row in details):
        raise SystemExit("Some Ragas metrics failed; see per-case ragas_errors in the report.")


if __name__ == "__main__":
    asyncio.run(main())
