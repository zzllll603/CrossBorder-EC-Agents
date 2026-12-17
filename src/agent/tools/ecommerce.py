"""跨境电商工具。知识检索和写入始终使用当前聊天的用户上下文。"""
from typing import Annotated, Literal

from langchain_core.tools import tool
from langgraph.config import get_stream_writer
from langgraph.types import interrupt
from pydantic import Field, StringConstraints

from ...ecommerce.catalog import MARKET_TOOLS, Marketplace, SKU
from ...ecommerce.knowledge import answer_knowledge, retrieve
from ...ecommerce.rag.config import Locale, RagMarketplace
from ...ecommerce.listing import FULL_LISTING, Section, create_draft
from ...ecommerce.market import MarketService, MarketSource, MarketStore
from ...ecommerce.policies import ListingPolicyStore
from ...ecommerce.repository import AmbiguousProductSKU, apply_listing_decision, get_repository
from ...ecommerce.task_repository import TaskRepository
from ..observability import event
from ..runtime_context import ListingRevision, get_current_user_id, get_request_state

DraftID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Keyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@tool
def plan_operations(
    marketplace: Marketplace,
    operations: Annotated[list[Literal["competitors", "keywords", "reviews", "listing"]], Field(min_length=1, max_length=4)],
) -> dict:
    """将已识别的运营目标转换为受支持的任务步骤。研究步骤无前置依赖，Listing 使用其结果。"""
    delegation = {
        "competitors": ("competitor", "对比竞品价格、评分、卖点与已知快照"),
        "keywords": ("keyword", "筛选核心词与长尾词"),
        "reviews": ("review-analyst", "总结评论情感和消费者痛点"),
        "listing": ("listing", "检索产品证据、生成并校验站点文案"),
    }
    steps = [
        {"operation": name, "agent": delegation[name][0], "task": delegation[name][1],
         "depends_on": [key for key in dict.fromkeys(operations) if key != "listing"] if name == "listing" else []}
        for name in delegation if name in operations
    ]
    if "listing" in operations:
        steps.append({"operation": "human_review", "task": "确认草稿及校验结果后保存",
                      "depends_on": ["listing"]})
    return {"marketplace": marketplace, "steps": steps}


@tool
async def search_product(sku: SKU, marketplace: Marketplace | None = None) -> dict:
    """按产品 SKU 查询规格与功能。已知目标站点时传入 marketplace。"""
    try:
        product = await get_repository().product(get_current_user_id(), sku, marketplace)
    except AmbiguousProductSKU as exc:
        return {"error": "PRODUCT_MARKETPLACE_REQUIRED", "message": str(exc)}
    return product or {"error": "PRODUCT_NOT_FOUND", "message": "请先登记对应 SKU 的产品事实"}


@tool
async def retrieve_knowledge(
    marketplace: RagMarketplace, query: Annotated[str, StringConstraints(min_length=2, max_length=500)],
    sku: SKU | None = None, limit: Annotated[int, Field(ge=1, le=5)] = 5,
    locale: Locale | None = None,
    kinds: list[Literal["product", "policy", "keywords", "research"]] | None = None,
) -> dict:
    """在指定站点、语言和 SKU 范围内混合检索并精排。返回版本、页码及可追溯引用。"""
    return await retrieve(get_repository(), get_current_user_id(), marketplace, sku, query, limit,
                          locale=locale, kinds=kinds)


@tool
async def answer_product_knowledge(
    marketplace: RagMarketplace, question: Annotated[str, StringConstraints(min_length=2, max_length=600)],
    sku: SKU | None = None, locale: Locale | None = None, reply_locale: Locale = "zh-CN",
) -> dict:
    """结合商品目录与 Milvus 已索引资料回答跨境知识问题。返回带引用陈述和证据不足标记。"""
    return await answer_knowledge(get_repository(), get_current_user_id(), marketplace, sku, question,
                                  locale=locale, reply_locale=reply_locale)


def make_listing_tool(model):
    @tool
    async def draft_listing(
        marketplace: Marketplace, sku: SKU,
        sections: Annotated[list[Section], Field(min_length=1, max_length=3)] | None = None,
        required_keywords: Annotated[list[Keyword], Field(max_length=6)] | None = None,
        instructions: Annotated[str, StringConstraints(max_length=2000)] = "",
        previous_draft_id: DraftID | None = None,
        market_source: MarketSource = "auto",
    ) -> dict:
        """生成站点 Listing 草稿，核验产品参数、关键词与语义，失败最多改写两次。

        market_source 为 simulator 时参考账号维护的模拟关键词。
        """
        writer = get_stream_writer()

        def notify(stage, attempt):
            writer({"type": "listing_progress", "stage": stage, "attempt": attempt})
            event("listing.progress", event_output={"stage": stage, "attempt": attempt}, stage=stage)

        repository = get_repository()
        user_id = get_current_user_id()
        state = get_request_state()
        if state is not None and state.listing_revision is None and previous_draft_id:
            previous = await repository.listing(user_id, previous_draft_id)
            if (previous and previous["status"] == "revision_requested"
                    and (previous["marketplace"], previous["sku"]) == (marketplace, sku)):
                task_id = await TaskRepository(repository.db).task_id_for_draft(user_id, previous_draft_id)
                if task_id:
                    return {"error": "RETRY_OPERATIONS_TASK", "task_id": task_id,
                            "message": "请通过 retry_operations_task 恢复原运营任务。"}
                if state.listing_revision is None:
                    state.listing_revision = ListingRevision(previous_draft_id, marketplace, sku)
        revision = state.listing_revision if state is not None else None
        if revision is not None:
            if (previous_draft_id, marketplace, sku) != (revision.previous_draft_id, revision.marketplace, revision.sku):
                if revision.generation_started:
                    return revision.duplicate_result()
                return {"error": "REVISION_INPUT_MISMATCH", "previous_draft_id": revision.previous_draft_id,
                        "marketplace": revision.marketplace, "sku": revision.sku,
                        "message": "请使用待改草稿的原 ID、站点和 SKU 生成修订。"}
            if revision.generation_started:
                return revision.duplicate_result()
            revision.delegated = True
            revision.generation_started = True

        result = await create_draft(
            repository, model, user_id, marketplace, sku,
            list(dict.fromkeys(sections or FULL_LISTING)), list(dict.fromkeys(required_keywords or [])),
            instructions, notify, previous_draft_id,
            market_service=MarketService(MarketStore(repository.db)),
            policy_store=ListingPolicyStore(repository.db),
            market_source=market_source,
        )
        draft_id = result.get("draft_id")
        if revision is not None and not result.get("error") and isinstance(draft_id, str):
            revision.draft_id = draft_id
        return result

    return draft_listing


@tool
async def get_publication_status(marketplace: Marketplace, sku: SKU) -> dict:
    """查询本站点 SKU 最近的店铺上架记录，区分本地模拟、等待批准、平台受理和已确认上架。仅查询。"""
    from ...ecommerce.publications import Publications

    rows = await Publications(get_repository().db).history(get_current_user_id(), marketplace, sku, limit=11)
    for row in rows:
        row["updated_at"] = row["updated_at"].isoformat()
    return {"marketplace": marketplace, "sku": sku, "records": rows[:10], "truncated": len(rows) > 10}


@tool
async def review_listing(draft_id: DraftID) -> dict:
    """暂停并展示用户可审核的原始草稿。若校验通过且用户批准，将该草稿保存为正式版本。"""
    repository = get_repository()
    user_id = get_current_user_id()
    draft = await repository.listing(user_id, draft_id)
    if not draft:
        return {"error": "DRAFT_NOT_FOUND"}
    if draft["status"] != "draft":
        return {"draft_id": draft_id, "status": draft["status"], "content": draft["content"]}
    allowed = ["approve", "revise", "reject"] if draft["validation"]["passed"] else ["revise", "reject"]
    payload = {"type": "listing_review", "draft_id": draft_id, "marketplace": draft["marketplace"],
               "sku": draft["sku"], "content": draft["content"], "validation": draft["validation"],
               "allowed_decisions": allowed}
    while True:
        response = interrupt(payload)
        if isinstance(response, dict) and response.get("draft_id") == draft_id:
            decision = response.get("decision")
            feedback = response.get("feedback", "")
            valid_feedback = isinstance(feedback, str) and len(feedback) <= 2000
            if decision in allowed and valid_feedback and (decision != "revise" or feedback.strip()):
                break
        payload = {**payload, "message": "请重新选择审核操作，要求修改时请填写反馈。"}
    state = get_request_state()
    task_id = (
        await TaskRepository(repository.db).task_id_for_draft(user_id, draft_id)
        if state is not None and decision == "revise" else None
    )
    saved = await apply_listing_decision(repository, user_id, draft, draft_id, decision, feedback)
    if saved.get("error"):
        return {"draft_id": draft_id, **saved}
    if state is not None and decision == "revise" and saved["status"] == "revision_requested" and not task_id:
        state.listing_revision = ListingRevision(draft_id, draft["marketplace"], draft["sku"])
    return {"draft_id": draft_id, "status": saved["status"], "content": saved["content"],
            "feedback": saved.get("human_feedback", ""), **({"task_id": task_id} if task_id else {})}


MCP_MARKET_TOOLS = {function.__name__: tool(function) for function in MARKET_TOOLS}
