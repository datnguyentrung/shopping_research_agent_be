import asyncio
import logging
import os
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.entities.user_style import UserStyle
from app.repositories.user_style_repository import UserStyleRepository
from app.services.graph_service import get_outfit_pairing_logic
from app.services.lite_llm.generate_optimized_search_query_service import analyze_and_formulate_query
from app.services.search_service import run_parallel_searches
from app.services.reranker_service import rank_products_with_llm_stream
from app.schema.product_schemas import CapturedData
from app.schema.recommendation_schemas import (
    PersonalizedRecommendationResponse,
    ProductCategory,
)
from app.utils.download_image_from_url import download_image_from_url

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────

MIN_PRODUCTS = 5
MAX_PRODUCTS = 10

_CATEGORY_HINTS: dict[str, set[str]] = {
    "Full-body": {
        "váy", "đầm", "dress", "jumpsuit", "romper", "gown", "midi", "maxi"
    },
    "Lower-body": {
        "quần", "pants", "jeans", "shorts", "skirt", "trousers",
        "legging", "jogger", "kaki", "short", "âu", "jean"
    },
    "Upper-body": {
        "áo", "shirt", "jacket", "coat", "bomber", "hoodie",
        "sweater", "blouse", "polo", "vest", "cardigan", "khoác",
        "thun", "sơ mi", "len", "tee", "top"
    }
}


def _filter_by_category(products: list, target_category: str) -> list:
    """
    Loại bỏ sản phẩm rõ ràng KHÔNG thuộc target_category.
    Nếu không đoán được category (None) → giữ lại để tránh false negative.
    """
    filtered = []
    for prod in products:
        p_dict = prod.model_dump(by_alias=False) if hasattr(prod, "model_dump") else prod
        name = p_dict.get("name", "")
        guessed = _infer_product_category(name)

        # Chỉ loại bỏ khi CHẮC CHẮN sai category
        if guessed is not None and guessed != target_category:
            continue
        filtered.append(prod)

    return filtered

# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────

def _infer_product_category(name: str) -> Optional[str]:
    """Xác định category từ tên sản phẩm bằng heuristic."""
    n = name.lower()
    if any(kw in n for kw in _CATEGORY_HINTS["Full-body"]):
        return "Full-body"
    if any(kw in n for kw in _CATEGORY_HINTS["Lower-body"]):
        return "Lower-body"
    if any(kw in n for kw in _CATEGORY_HINTS["Upper-body"]):
        return "Upper-body"
    return None

# ─────────────────────────────────────────────
# CORE: search + rerank cho một category
# ─────────────────────────────────────────────

async def _fetch_ranked_products(
    query: str,
    user_message: str,
    style_answers: list,
    trace_id: str,
    target_category: str | None = None,
) -> list[CapturedData]:
    """
    1. run_parallel_searches  (Vertex + Serper)
    2. rank_products_with_llm_stream (LLM reranker)
    3. Đảm bảo MIN_PRODUCTS ≤ output ≤ MAX_PRODUCTS
    """
    logger.info("[PersonalizedRec] Searching '%s'", query)

    raw = await run_parallel_searches(
        keyword_vi=query,
        trace_id=trace_id,
    )

    if not raw:
        logger.warning("[PersonalizedRec] No raw products for query: %s", query)
        return []

    if target_category:
        raw = _filter_by_category(raw, target_category)
        logger.info("[PersonalizedRec] After category filter: %d products remain", len(raw))

    logger.info("[PersonalizedRec] raw=%d products from parallel search", len(raw))

    ranked: list[CapturedData] = []
    seen_ids: set[str] = set()

    async for product in rank_products_with_llm_stream(
        filtered_products=raw,
        user_message=user_message,
        answers=style_answers,
        trace_id=trace_id,
    ):
        p_dict = product.model_dump(by_alias=False) if hasattr(product, "model_dump") else product
        pid = str(p_dict.get("product_id", ""))

        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        ranked.append(product)

        if len(ranked) >= MAX_PRODUCTS:
            break

    # ── Fallback: bổ sung từ raw nếu reranker trả về ít hơn MIN ──
    if len(ranked) < MIN_PRODUCTS:
        for p in raw:
            p_dict = p.model_dump(by_alias=False) if hasattr(p, "model_dump") else p
            pid = str(p_dict.get("product_id", ""))
            if pid not in seen_ids:
                seen_ids.add(pid)
                ranked.append(p)
            if len(ranked) >= MIN_PRODUCTS:
                break

    logger.info("[PersonalizedRec] Final ranked count: %d", len(ranked))
    return ranked[:MAX_PRODUCTS]


# ─────────────────────────────────────────────
# PUBLIC API
# ─────────────────────────────────────────────
async def get_personalized_outfit_recommendations(
    db: Session,
    user_id: UUID,
    user_image_path: str,
    product_image_url: Optional[str] = None,
    product_name: Optional[str] = None,
    trace_id: str = "personalized",
) -> list[PersonalizedRecommendationResponse]:

    # ── STEP 1: Lấy Top Styles ──
    repo = UserStyleRepository(db)
    top_styles = repo.get_top_3_style_by_user_id(user_id)
    style_names = [s.style_id for s in top_styles]

    # [NEW] Gọi Neo4j để lấy bộ luật phối đồ
    from app.services.graph_service import get_outfit_pairing_logic
    graph_knowledge = get_outfit_pairing_logic(style_names, limit=2)
    logger.info(f"[PersonalizedRec] GraphRAG extracted pairs: {graph_knowledge}")

    # ── STEP 2: Tải ảnh sản phẩm (nếu có) ──
    product_temp_path = None
    is_temp = False
    if product_image_url and product_image_url.startswith("http"):
        product_temp_path = await download_image_from_url(product_image_url)
        is_temp = True
    elif product_image_url and os.path.isfile(product_image_url):
        product_temp_path = product_image_url

    # ── STEP 3: Gọi ALL-IN-ONE VISION AGENT ──
    try:
        ai_analysis = await analyze_and_formulate_query(
            person_image_path=user_image_path,
            garment_image_path=product_temp_path,
            product_name=product_name,
            top_styles=style_names,
            graph_knowledge=graph_knowledge  # [NEW] Bơm Graph data vào LLM
        )
    finally:
        if is_temp and product_temp_path and os.path.exists(product_temp_path):
            os.remove(product_temp_path)

    detected_category = ai_analysis.get("garment_category")
    if detected_category == "Unknown":
        detected_category = _infer_product_category(product_name or "")

    person_context = f"{ai_analysis.get('person_body_type', '')} {ai_analysis.get('person_skin_tone', '')}".strip()

    # [NEW] Lấy lý do Graph để đưa vào Reranker
    graph_reasoning = ai_analysis.get("graph_reasoning", "")

    # ── STEP 4: Build & run searches ──
    style_answers = [{"selected_options": style_names}] if style_names else []
    responses: list[PersonalizedRecommendationResponse] = []

    def make_task(cat: str, search_query: str) -> asyncio.Task:
        shape_text = f" phù hợp với dáng {person_context}" if person_context else ""
        product_text = f" phối cùng {product_name}" if product_name else " để hoàn thiện set đồ"

        # [MODIFIED] Tiêm lý do Graph vào user_message để Agent Reranker có căn cứ chấm điểm
        user_message = f"Gợi ý {cat}{shape_text},{product_text}."
        if graph_reasoning:
            user_message += f" LÝ DO TỪ KNOWLEDGE GRAPH: {graph_reasoning}"

        return asyncio.create_task(
            _fetch_ranked_products(
                query=search_query,
                user_message=user_message,
                style_answers=style_answers,
                trace_id=f"{trace_id}_{cat.lower().replace('-', '_')}",
                target_category=cat,
            )
        )

    tasks = {}
    if detected_category == "Upper-body":
        query = ai_analysis.get("search_query_lower", "quần thời trang")
        tasks["Lower-body"] = make_task("Lower-body", query)

    elif detected_category == "Lower-body":
        query = ai_analysis.get("search_query_upper", "áo thời trang")
        tasks["Upper-body"] = make_task("Upper-body", query)

    else:
        tasks["Upper-body"] = make_task("Upper-body", ai_analysis.get("search_query_upper", "áo thời trang"))
        tasks["Lower-body"] = make_task("Lower-body", ai_analysis.get("search_query_lower", "quần thời trang"))

    results = await asyncio.gather(*tasks.values(), return_exceptions=True)

    for cat, result in zip(tasks.keys(), results):
        if isinstance(result, Exception):
            logger.error("[PersonalizedRec] Error for %s: %s", cat, result)
            continue
        if result:
            responses.append(PersonalizedRecommendationResponse(
                product_category=ProductCategory(cat),
                products=result,
            ))

    return responses