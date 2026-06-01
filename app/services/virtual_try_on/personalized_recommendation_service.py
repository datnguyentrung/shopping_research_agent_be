import asyncio
import logging
import os
from typing import Optional, AsyncGenerator
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.ui_chunks import A2UIChunk
from app.repositories.user_style_repository import UserStyleRepository
from app.services.graph.graph_tracking_service import GraphTrackingService
from app.services.lite_llm.generate_optimized_search_query_service import analyze_and_formulate_query
from app.services.search_service import run_parallel_searches
from app.services.reranker_service import rank_products_with_llm_stream
from app.schema.product_schemas import CapturedData
from app.schema.recommendation_schemas import (
    PersonalizedRecommendationResponse,
    ProductCategory, PersonalizedRecommendationResult,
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
async def _fetch_ranked_products_stream(
        query: str,
        user_message: str,
        style_answers: list,
        trace_id: str,
        queue: asyncio.Queue,  # Nhận queue điều phối từ hàm cha
        target_category: str | None = None,
) -> list[CapturedData]:
    """
    1. run_parallel_searches  (Vertex + Serper)
    2. rank_products_with_llm_stream (LLM reranker)
    3. Đảm bảo MIN_PRODUCTS ≤ output ≤ MAX_PRODUCTS
    """
    logger.info("[PersonalizedRec] Searching '%s'", query)

    await queue.put(A2UIChunk(
        a2ui={"type": "a2ui_processing_status",
              "data": {"statusText": f"🔍 [{target_category}] Đang quét sản phẩm trên hệ thống...",
                       "progressPercent": 55}}
    ))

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

    # ── Tiến độ chi tiết: Đưa vào Reranker ──
    await queue.put(A2UIChunk(
        a2ui={"type": "a2ui_processing_status",
              "data": {"statusText": f"⚖️ [{target_category}] Đang gửi {len(raw)} sản phẩm vào AI chấm điểm...",
                       "progressPercent": 70}}
    ))

    ranked: list[CapturedData] = []
    seen_ids: set[str] = set()

    async for product in rank_products_with_llm_stream(
            filtered_products=raw,
            user_message=user_message,
            answers=style_answers,
            trace_id=trace_id,
    ):
        p_dict = product.model_dump(by_alias=False) if hasattr(product, "model_dump") else product
        raw_pid = p_dict.get("productId") or p_dict.get("product_id")
        pid = str(raw_pid) if raw_pid is not None else ""

        if not pid:
            continue  # Bỏ qua nếu dữ liệu dị thường không có ID

        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        ranked.append(product)

        safe_product_payload = product.model_dump(by_alias=True) if hasattr(product, "model_dump") else product

        await queue.put(A2UIChunk(
            a2ui={
                "type": "a2ui_single_product_received",
                "data": {
                    "category": target_category,
                    "product": safe_product_payload
                }
            }
        ))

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

                # 🔥 SỬA TẠI ĐÂY: Áp dụng tương tự cho biến p
                safe_p_payload = p.model_dump(by_alias=True) if hasattr(p, "model_dump") else p

                await queue.put(A2UIChunk(
                    a2ui={
                        "type": "a2ui_single_product_received",
                        "data": {"category": target_category, "product": safe_p_payload}
                    }
                ))
            if len(ranked) >= MIN_PRODUCTS:
                break

    logger.info("[PersonalizedRec] Final ranked count: %d", len(ranked))
    return ranked[:MAX_PRODUCTS]


# ─────────────────────────────────────────────
# PUBLIC API
# ─────────────────────────────────────────────
async def get_personalized_outfit_recommendations_stream(
        db: Session,
        user_id: UUID,
        user_image_path: str,
        product_image_url: Optional[str] = None,
        product_name: Optional[str] = None,
        trace_id: str = "personalized",
) -> AsyncGenerator[A2UIChunk, None]:
    # ── 25%: Phân tích phong cách cá nhân ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": "🧠 AI đang phân tích vóc dáng và phong cách của bạn...",
                "progressPercent": 25,
            },
        }
    )

    # ── STEP 1: Lấy Top Styles ──
    repo = UserStyleRepository(db)
    top_styles = repo.get_top_3_style_by_user_id(user_id)
    style_names = [s.style_id for s in top_styles]

    # [NEW] Gọi Neo4j để lấy bộ luật phối đồ
    graph_knowledge = GraphTrackingService.get_outfit_pairing_logic(style_names, limit=2)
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
    # ── 40%: Phân tích phong cách cá nhân ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": "🕸️ Đang tra cứu bộ quy tắc phối đồ thông minh...",
                "progressPercent": 40,
            },
        }
    )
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

    if graph_reasoning:
        logger.info("[PersonalizedRec] ✓ Lấy thành công graph_reasoning: %s", graph_reasoning)
    else:
        logger.warning("[PersonalizedRec] ⚠ ai_analysis không trả về graph_reasoning (hoặc rỗng)")

    # ── STEP 4: Build & run searches ──
    # ── 55%: Tìm kiếm song song ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": "🔎 Lục lọi hàng ngàn sản phẩm phù hợp với bạn...",
                "progressPercent": 55,
            },
        }
    )
    # ── STEP 4: Cấu hình Khởi tạo Queue & Workers ──
    queue = asyncio.Queue()
    style_answers = [{"selected_options": style_names}] if style_names else []

    async def worker_wrapper(cat: str, search_query: str):
        shape_text = f" phù hợp với dáng {person_context}" if person_context else ""
        product_text = f" phối cùng {product_name}" if product_name else " để hoàn thiện set đồ"
        user_message = f"Gợi ý {cat}{shape_text},{product_text}."
        if graph_reasoning:
            user_message += f" LÝ DO TỪ KNOWLEDGE GRAPH: {graph_reasoning}"

        # Gọi hàm xử lý đã tiêm queue vào trong
        res = await _fetch_ranked_products_stream(
            query=search_query, user_message=user_message, style_answers=style_answers,
            trace_id=f"{trace_id}_{cat.lower().replace('-', '_')}", target_category=cat, queue=queue
        )
        return cat, res

    # Producer: Chạy song song gom kết quả rồi đẩy mảng tổng vào Queue làm mốc chặn dứt điểm
    async def producer_task():
        tasks = []
        # 🔥 FIX: Dùng `or` để chặn đứng chuỗi rỗng "" hoặc None từ LLM
        query_upper = ai_analysis.get("search_query_upper") or "áo thời trang"
        query_lower = ai_analysis.get("search_query_lower") or "quần thời trang"

        if detected_category == "Upper-body":
            tasks.append(worker_wrapper("Lower-body", query_lower))
        elif detected_category == "Lower-body":
            tasks.append(worker_wrapper("Upper-body", query_upper))
        else:
            tasks.append(worker_wrapper("Upper-body", query_upper))
            tasks.append(worker_wrapper("Lower-body", query_lower))
        results = await asyncio.gather(*tasks, return_exceptions=True)
        await queue.put(results)  # Đóng vai trò làm Sentinel kết thúc vòng lặp chính

    # Kích hoạt producer chạy nền
    asyncio.create_task(producer_task())

    # ── STEP 5: Consumer Loop (Xử lý không nghẽn hoàn toàn) ──
    worker_results = []
    while True:
        item = await queue.get()

        # Nếu nhận được tín hiệu mảng từ gather, nghĩa là tất cả các nhánh song song đã hoàn tất
        if isinstance(item, list):
            worker_results = item
            queue.task_done()
            break

        # Ngược lại, đây là chunk chi tiết hoặc sản phẩm đơn lẻ, bốc ra yield thẳng cho Router luôn!
        yield item
        queue.task_done()

    # ── STEP 6: Tạo cấu trúc tổng hợp cuối cùng để đồng bộ dữ liệu (nếu cần) ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": "⭐ AI đang hoàn thiện gói gợi ý tổng hợp...",
                "progressPercent": 90}
        })

    list_personalize_recommend: list[PersonalizedRecommendationResponse] = []
    for entry in worker_results:
        if isinstance(entry, Exception) or not entry:
            logger.error(f"[PersonalizedRec] Worker task crashed: {entry}", exc_info=True)
            continue
        cat, result = entry
        if result:
            list_personalize_recommend.append(PersonalizedRecommendationResponse(
                product_category=ProductCategory(cat), products=result,
            ))

    final_result = PersonalizedRecommendationResult(
        reason_recommend=graph_reasoning,
        personalized_recommendation_responses=list_personalize_recommend
    )

    # Yield chunk tổng để FE đồng bộ lại State của toàn bộ session chat
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_outfit_recommendation",
            "data": final_result.model_dump(by_alias=True)
        })

    # Hoàn tất tiến trình toàn vẹn
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": "🎉 Xong! Bộ gợi ý phối đồ đã được hiển thị mượt mà.",
                "progressPercent": 100}
        })
