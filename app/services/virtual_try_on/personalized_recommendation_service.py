import asyncio
import logging
import os
from typing import Optional, List
from uuid import UUID

from sqlalchemy.orm import Session

from app.entities.user_style import UserStyle
from app.repositories.user_style_repository import UserStyleRepository
from app.services.search_service import run_parallel_searches
from app.services.reranker_service import rank_products_with_llm_stream
from app.services.lite_llm.garment_analyzer_service import generate_dynamic_garment_des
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

# Base Vietnamese search keywords theo từng category
_BASE_KEYWORDS: dict[str, list[str]] = {
    "Upper-body": [
        "áo thun", "áo sơ mi", "áo khoác", "áo len", "áo hoodie",
        "áo sweater", "áo polo", "áo blouse",
    ],
    "Lower-body": [
        "quần jean", "quần âu", "quần short", "quần jogger",
        "quần legging", "quần kaki", "chân váy",
    ],
    "Dress": [
        "váy đầm", "đầm liền thân", "jumpsuit", "váy dài", "váy midi",
    ],
}

# Vocabulary mở rộng cho từng style → dùng để enrich query
_STYLE_TERMS: dict[str, str] = {
    "minimalist":   "basic tối giản trơn đơn giản",
    "vintage":      "vintage cổ điển retro",
    "office_wear":  "công sở lịch sự formal thanh lịch",
    "streetwear":   "streetwear cá tính oversize",
    "bohemian":     "boho rộng rãi tự do",
    "athleisure":   "thể thao sporty năng động",
    "dark_academia": "học thuật preppy kẻ sọc",
    "cyberpunk":    "cá tính độc đáo futuristic",
}

# Nếu detect được category của sản phẩm → tìm complementary
_COMPLEMENT_MAP: dict[str, list[str]] = {
    "Upper-body": ["Lower-body"],
    "Lower-body": ["Upper-body"],
    "Dress":      ["Upper-body", "Lower-body"],   # Dress → gợi ý cả 2 để mix
}

# Từ khóa heuristic để nhận dạng category từ product_name
_UPPER_HINTS = [
    "áo", "shirt", "jacket", "coat", "blouse", "top", "sweater",
    "hoodie", "tee", "polo", "vest", "cardigan",
]
_LOWER_HINTS = [
    "quần", "pants", "jeans", "shorts", "skirt", "trousers",
    "legging", "jogger", "kaki",
]
_DRESS_HINTS = [
    "váy", "đầm", "dress", "jumpsuit", "romper", "gown",
]


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────

def _infer_category_from_name(name: str) -> Optional[str]:
    """Xác định category từ tên sản phẩm bằng heuristic."""
    n = name.lower()
    if any(kw in n for kw in _DRESS_HINTS):
        return "Dress"
    if any(kw in n for kw in _UPPER_HINTS):
        return "Upper-body"
    if any(kw in n for kw in _LOWER_HINTS):
        return "Lower-body"
    return None


def _build_search_query(
    category: str,
    top_styles: list[UserStyle],
    product_context: str = "",
) -> str:
    """
    Ghép query tìm kiếm:
      <base_keyword> <style_term_1> <style_term_2> [product_context]

    VD: "áo thun basic tối giản phối với quần jean xanh"
    """
    base = _BASE_KEYWORDS.get(category, ["thời trang"])[0]

    style_terms: list[str] = []
    for style in top_styles[:2]:
        raw = _STYLE_TERMS.get(style.style_id, "")
        if raw:
            style_terms.append(raw.split()[0])   # chỉ lấy từ đầu tiên

    parts = [base] + style_terms
    if product_context:
        parts.append(f"phối với {product_context}")

    return " ".join(parts).strip()


def _build_user_message(
    category: str,
    top_styles: list[UserStyle],
    product_context: str = "",
) -> str:
    style_label = ", ".join(
        s.style_id for s in top_styles[:2]
    ) or "thời trang đa năng"

    base = {
        "Upper-body": "áo",
        "Lower-body": "quần",
        "Dress":      "váy đầm",
    }.get(category, "trang phục")

    msg = f"Gợi ý {base} phong cách {style_label}"
    if product_context:
        msg += f", phối với {product_context}"
    return msg


# ─────────────────────────────────────────────
# CORE: search + rerank cho một category
# ─────────────────────────────────────────────

async def _fetch_ranked_products(
    query: str,
    user_message: str,
    style_answers: list,
    trace_id: str,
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
    user_image_path: str,                  # local temp path – ảnh người dùng (bắt buộc)
    product_image_url: Optional[str] = None,  # URL hoặc local path ảnh sản phẩm
    product_name: Optional[str] = None,       # tên sản phẩm
    trace_id: str = "personalized",
) -> list[PersonalizedRecommendationResponse]:
    """
    Luồng gợi ý trang phục cá nhân hóa.

    CASE A – Có sản phẩm (image URL hoặc tên):
        • Phân tích category của sản phẩm (Vision Agent / heuristic)
        • Tìm đồ PHỐI (complement):
            Upper-body  → Lower-body
            Lower-body  → Upper-body
            Dress       → Upper-body + Lower-body
        • Mỗi category: min 5, max 10 sản phẩm

    CASE B – Không có sản phẩm:
        • Tìm cả Upper-body lẫn Lower-body
        • Mỗi loại: min 5, max 10 sản phẩm
        • Chạy song song để giảm latency

    Returns: List[PersonalizedRecommendationResponse]
    """

    # ── STEP 1: Style preferences ──
    repo = UserStyleRepository(db)
    top_styles = repo.get_top_3_style_by_user_id(user_id)
    logger.info(
        "[PersonalizedRec] user=%s styles=%s",
        user_id,
        [s.style_id for s in top_styles],
    )

    # Fallback nếu chưa có style data
    style_answers = (
        [{"selected_options": [s.style_id for s in top_styles]}]
        if top_styles
        else []
    )

    # ── STEP 2: Xác định category của sản phẩm (nếu có) ──
    detected_category: Optional[str] = None
    product_temp_path: Optional[str] = None
    is_temp = False

    try:
        if product_image_url:
            # Download nếu là HTTP URL
            if product_image_url.startswith("http"):
                product_temp_path = await download_image_from_url(product_image_url)
                is_temp = True
            else:
                product_temp_path = product_image_url

            # Vision Agent phân tích ảnh
            _prompt, detected_category = await generate_dynamic_garment_des(
                garment_image_path=product_temp_path,
                product_name=product_name or "clothing item",
            )
            logger.info("[PersonalizedRec] Vision category: %s", detected_category)

        elif product_name:
            # Chỉ có tên → heuristic
            detected_category = _infer_category_from_name(product_name)
            logger.info("[PersonalizedRec] Heuristic category: %s", detected_category)

    finally:
        if is_temp and product_temp_path and os.path.exists(product_temp_path):
            os.remove(product_temp_path)

    # ── STEP 3: Build & run searches ──
    responses: list[PersonalizedRecommendationResponse] = []

    if detected_category:
        # ─── CASE A: tìm đồ phối ───
        complement_cats = _COMPLEMENT_MAP.get(detected_category, ["Lower-body"])
        context = product_name or detected_category

        tasks = {
            cat: asyncio.create_task(
                _fetch_ranked_products(
                    query=_build_search_query(cat, top_styles, context),
                    user_message=_build_user_message(cat, top_styles, context),
                    style_answers=style_answers,
                    trace_id=f"{trace_id}_{cat.lower().replace('-', '_')}",
                )
            )
            for cat in complement_cats
        }

        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

        for cat, result in zip(tasks.keys(), results):
            if isinstance(result, Exception):
                logger.error("[PersonalizedRec] Error for %s: %s", cat, result)
                continue
            if result:
                responses.append(
                    PersonalizedRecommendationResponse(
                        product_category=ProductCategory(cat),
                        products=result,
                    )
                )

    else:
        # ─── CASE B: không có sản phẩm → tìm cả upper + lower song song ───
        logger.info("[PersonalizedRec] No product → searching Upper + Lower in parallel")

        upper_task = asyncio.create_task(
            _fetch_ranked_products(
                query=_build_search_query("Upper-body", top_styles),
                user_message=_build_user_message("Upper-body", top_styles),
                style_answers=style_answers,
                trace_id=f"{trace_id}_upper",
            )
        )
        lower_task = asyncio.create_task(
            _fetch_ranked_products(
                query=_build_search_query("Lower-body", top_styles),
                user_message=_build_user_message("Lower-body", top_styles),
                style_answers=style_answers,
                trace_id=f"{trace_id}_lower",
            )
        )

        upper_results, lower_results = await asyncio.gather(
            upper_task, lower_task, return_exceptions=True
        )

        for cat, result in [("Upper-body", upper_results), ("Lower-body", lower_results)]:
            if isinstance(result, Exception):
                logger.error("[PersonalizedRec] Error for %s: %s", cat, result)
                continue
            if result:
                responses.append(
                    PersonalizedRecommendationResponse(
                        product_category=ProductCategory(cat),
                        products=result,
                    )
                )

    return responses