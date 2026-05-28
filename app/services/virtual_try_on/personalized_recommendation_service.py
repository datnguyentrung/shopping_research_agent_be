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
from app.services.lite_llm.garment_analyzer_service import generate_dynamic_garment_des, analyze_person_image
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
_FULL_HINTS = [
    "váy", "đầm", "dress", "jumpsuit", "romper", "gown",
]


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────

def _infer_category_from_name(name: str) -> Optional[str]:
    """Xác định category từ tên sản phẩm bằng heuristic."""
    n = name.lower()
    if any(kw in n for kw in _FULL_HINTS):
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
    person_context: str = "",   # THÊM
) -> str:
    """
    Ghép query tìm kiếm:
      <base_keyword> <style_term_1> <style_term_2> [product_context]

    VD: "áo thun basic tối giản phối với quần jean xanh"
    """
    base = _BASE_KEYWORDS.get(category, ["thời trang"])[0]
    style_terms = [
        _STYLE_TERMS.get(s.style_id, "").split()[0]
        for s in top_styles[:2]
        if _STYLE_TERMS.get(s.style_id)
    ]
    parts = [base] + style_terms
    if person_context:
        parts.append(person_context)  # "slim minimalist"
    if product_context:
        parts.append(f"phối với {product_context}")
    return " ".join(parts).strip()


def _build_user_message(
    category: str,
    top_styles: list,
    product_context: str = "",
    person_context: str = "",  # ← THÊM
) -> str:
    style_label = ", ".join(s.style_id for s in top_styles[:2]) or "thời trang đa năng"
    base = {"Upper-body": "áo", "Lower-body": "quần", "Dress": "váy đầm"}.get(category, "trang phục")
    msg = f"Gợi ý {base} phong cách {style_label}"
    if person_context:
        msg += f" phù hợp vóc dáng {person_context}"  # "phù hợp vóc dáng slim minimalist"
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
    user_image_path: str,
    product_image_url: Optional[str] = None,
    product_name: Optional[str] = None,
    trace_id: str = "personalized",
) -> list[PersonalizedRecommendationResponse]:

    # ── STEP 1: Style + Person analysis (song song để giảm latency) ──
    repo = UserStyleRepository(db)
    top_styles_task = asyncio.create_task(
        asyncio.to_thread(repo.get_top_3_style_by_user_id, user_id)
    )
    person_attrs_task = asyncio.create_task(analyze_person_image(user_image_path))

    top_styles, person_attrs = await asyncio.gather(
        top_styles_task, person_attrs_task, return_exceptions=True
    )

    if isinstance(top_styles, Exception):
        logger.warning("[PersonalizedRec] Failed to get styles: %s", top_styles)
        top_styles = []
    if isinstance(person_attrs, Exception):
        logger.warning("[PersonalizedRec] Failed to analyze person: %s", person_attrs)
        person_attrs = {}

    logger.info("[PersonalizedRec] user=%s styles=%s person=%s",
                user_id, [s.style_id for s in top_styles], person_attrs)

    # Build style_answers cho reranker
    style_answers = []
    if top_styles:
        style_answers.append({"selected_options": [s.style_id for s in top_styles]})
    if person_attrs:
        style_answers.append({"selected_options": [
            f"vóc dáng {person_attrs.get('body_type', '')}",
            f"tông da {person_attrs.get('skin_tone', '')}",
        ]})

    # Build person_context string để enrich query
    person_context = " ".join(filter(None, [
        person_attrs.get("body_type"),
        person_attrs.get("current_style"),
    ])) if person_attrs else ""

    # ── STEP 2: Xác định category sản phẩm (nếu có) ──
    detected_category: Optional[str] = None
    product_temp_path: Optional[str] = None
    is_temp = False

    try:
        if product_image_url:
            if product_image_url.startswith("http"):
                try:
                    product_temp_path = await download_image_from_url(product_image_url)
                    is_temp = True
                except Exception as e:
                    logger.warning(
                        f"[PersonalizedRec] ⚠ Không thể tải ảnh ({e}). Bỏ qua Vision, chuyển sang Heuristic.")
                    product_temp_path = None  # Đánh dấu là không có ảnh hợp lệ
            else:
                # Nếu truyền link local thì kiểm tra file có tồn tại không
                if os.path.isfile(product_image_url):
                    product_temp_path = product_image_url
                else:
                    product_temp_path = None

            # 2. Quyết định luồng xử lý
            if product_temp_path:
                # Trường hợp tải ảnh THÀNH CÔNG -> Gọi Vision AI
                _, detected_category = await generate_dynamic_garment_des(
                    garment_image_path=product_temp_path,
                    product_name=product_name or "clothing item",
                )
                logger.info("[PersonalizedRec] ✓ Vision category: %s", detected_category)
            else:
                # Trường hợp tải ảnh THẤT BẠI -> Gọi Heuristic bằng text
                fallback_text = product_name or product_image_url
                detected_category = _infer_category_from_name(fallback_text)
                logger.info("[PersonalizedRec] ⚠ Heuristic fallback category: %s", detected_category)


        elif product_name:
            # Không có URL, chỉ có Tên sản phẩm
            detected_category = _infer_category_from_name(product_name)
            logger.info("[PersonalizedRec] ✓ Heuristic category: %s", detected_category)

    finally:
        if is_temp and product_temp_path and os.path.exists(product_temp_path):
            os.remove(product_temp_path)

    # ── STEP 3: Build & run searches ──
    responses: list[PersonalizedRecommendationResponse] = []

    def make_task(cat: str, product_context: str = "") -> asyncio.Task:
        return asyncio.create_task(
            _fetch_ranked_products(
                query=_build_search_query(cat, top_styles, product_context, person_context),  # ← TRUYỀN VÀO ĐÂY
                user_message=_build_user_message(cat, top_styles, product_context, person_context),  # ← VÀ ĐÂY
                style_answers=style_answers,
                trace_id=f"{trace_id}_{cat.lower().replace('-', '_')}",
            )
        )

    if detected_category:
        # CASE A: tìm đồ phối
        complement_cats = _COMPLEMENT_MAP.get(detected_category, ["Lower-body"])
        product_context = product_name or detected_category
        tasks = {cat: make_task(cat, product_context) for cat in complement_cats}
    else:
        # CASE B: không có sản phẩm → tìm upper + lower
        logger.info("[PersonalizedRec] No product → searching Upper + Lower in parallel")
        tasks = {
            "Upper-body": make_task("Upper-body"),
            "Lower-body": make_task("Lower-body"),
        }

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