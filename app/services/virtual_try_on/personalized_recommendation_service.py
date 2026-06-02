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
        shared_seen_ids: set[str] | None = None,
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
    seen_ids: set[str] = shared_seen_ids if shared_seen_ids is not None else set()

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

            # 🔥 SỬA VẤN ĐỀ 3: Lấy ID an toàn hỗ trợ cả camelCase lẫn snake_case
            raw_pid = p_dict.get("productId") or p_dict.get("product_id")
            pid = str(raw_pid) if raw_pid is not None else ""

            # Chỉ thêm vào nếu pid có giá trị thực sự (không rỗng)
            if pid and pid not in seen_ids:
                seen_ids.add(pid)
                ranked.append(p)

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
    """
    db chỉ được sử dụng TRƯỚC khi spawn async workers (UserStyleRepository).
    Không truyền db vào các worker chạy song song — SQLAlchemy Session
    không thread-safe cho concurrent async operations.
    """
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {"statusText": "🧠 AI đang phân tích vóc dáng và phong cách của bạn...", "progressPercent": 25}
        }
    )

    # ── STEP 1: Lấy Top Styles & Gọi GraphRAG theo sản phẩm mục tiêu ──
    repo = UserStyleRepository(db)
    top_styles = repo.get_top_3_style_by_user_id(user_id)
    style_names = [s.style_id for s in top_styles]

    # [CẢI TIẾN]: Truyền thêm product_name vào Graph để lấy đúng luật phối cho sản phẩm này
    graph_knowledge = GraphTrackingService.get_outfit_pairing_logic(style_names, product_name=product_name, limit=4)
    logger.info(f"[PersonalizedRec] GraphRAG extracted pairs for '{product_name}': {graph_knowledge}")

    # ── STEP 2: Tải ảnh sản phẩm (nếu có) ──
    product_temp_path = None
    is_temp = False
    if product_image_url and product_image_url.startswith("http"):
        product_temp_path = await download_image_from_url(product_image_url)
        is_temp = True
    elif product_image_url and os.path.isfile(product_image_url):
        product_temp_path = product_image_url

    # ── STEP 3: Gọi ALL-IN-ONE VISION AGENT ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {"statusText": "🕸️ Đang tra cứu bộ quy tắc phối đồ thông minh...", "progressPercent": 40}
        }
    )
    try:
        ai_analysis = await analyze_and_formulate_query(
            person_image_path=user_image_path,
            garment_image_path=product_temp_path,
            product_name=product_name,
            top_styles=style_names,
            graph_knowledge=graph_knowledge
        )
    finally:
        if is_temp and product_temp_path and os.path.exists(product_temp_path):
            os.remove(product_temp_path)

    detected_category = ai_analysis.get("garment_category")
    if detected_category == "Unknown":
        detected_category = _infer_product_category(product_name or "")

    person_context = f"{ai_analysis.get('person_body_type', '')} {ai_analysis.get('person_skin_tone', '')}".strip()
    graph_reasoning = ai_analysis.get("graph_reasoning", "")

    # ── STEP 4: Cấu hình Khởi tạo Queue & Workers thực thi song song ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {"statusText": "🔎 Đang kích hoạt 4 luồng quét sản phẩm chéo từ Knowledge Graph...",
                     "progressPercent": 55}
        }
    )

    queue = asyncio.Queue()
    style_answers = [{"selected_options": style_names}] if style_names else []
    global_seen_ids = set()

    # Hàm wrapper xử lý worker giữ nguyên cấu trúc an toàn của bạn
    async def worker_wrapper(cat: str, search_query: str, purpose_text: str):
        try:
            shape_text = f" phù hợp với dáng {person_context}" if person_context else ""
            user_message = f"Yêu cầu chấm điểm sản phẩm thuộc nhóm {cat}{shape_text}. Mục tiêu phối đồ: {purpose_text}."
            if graph_reasoning:
                user_message += f" BỐI CẢNH PHONG CÁCH: {graph_reasoning}"

            # 🔥 SỬA TẠI ĐÂY: Thay đổi tên parameter từ 'global_seen_ids' thành 'shared_seen_ids'
            res = await _fetch_ranked_products_stream(
                query=search_query, user_message=user_message, style_answers=style_answers,
                trace_id=f"{trace_id}_{cat.lower().replace('-', '_')}", target_category=cat,
                queue=queue,
                shared_seen_ids=global_seen_ids  # <-- ĐÃ ĐỔI TÊN ĐÚNG VỚI SIGNATURE CỦA HÀM
            )
            return cat, res
        except Exception as e:
            logger.error(f"[PersonalizedRec] Lỗi nhánh {cat} ({search_query}): {str(e)}")
            return cat, []

    # Tái cấu trúc bộ định tuyến 4 luồng Search chéo
    async def producer_task():
        tasks = []

        ai_upper = ai_analysis.get("search_query_upper") or "áo thời trang"
        ai_lower = ai_analysis.get("search_query_lower") or "quần thời trang"

        # 🔥 SỬA VẤN ĐỀ 1: Khử chuỗi "None"
        safe_prod_name = product_name if product_name else "trang phục của bạn"

        if detected_category == "Upper-body":
            # (LUỒNG QUẦN)
            lower_categories = []
            for pair in graph_knowledge:
                if pair["CompanionMacro"] != "Upper-body" and pair["Companion"] not in lower_categories:
                    lower_categories.append(pair["Companion"])
                elif pair["TargetMacro"] != "Upper-body" and pair["Target"] not in lower_categories:
                    lower_categories.append(pair["Target"])

            q1 = lower_categories[0] if len(lower_categories) > 0 else "quần tây nam"
            tasks.append(worker_wrapper(
                "Lower-body", f"{q1} dáng đẹp phối cùng {safe_prod_name}",
                f"Lựa chọn ưu tiên số 1: phối với {safe_prod_name}."
            ))

            q2 = lower_categories[1] if len(lower_categories) > 1 else "quần kaki nam"
            tasks.append(worker_wrapper(
                "Lower-body", f"{q2} thời trang phối {safe_prod_name}",
                f"Lựa chọn ưu tiên số 2: phong cách thay đổi khi phối cùng {safe_prod_name}."
            ))

            # (LUỒNG ÁO)
            tasks.append(
                worker_wrapper("Upper-body", ai_upper, f"Áo mặc lót bên trong, làm nền hoàn hảo cho {safe_prod_name}."))
            tasks.append(worker_wrapper("Upper-body", f"{safe_prod_name} phong cách kiểu mới",
                                        f"Áo khoác tương đồng phong cách với {safe_prod_name} để thay thế."))

        # 🔥 SỬA VẤN ĐỀ 2: Bắt rõ nhánh Lower-body bằng elif
        elif detected_category == "Lower-body":
            upper_categories = []
            for pair in graph_knowledge:
                if pair["CompanionMacro"] == "Upper-body" and pair["Companion"] not in upper_categories:
                    upper_categories.append(pair["Companion"])
                elif pair["TargetMacro"] == "Upper-body" and pair["Target"] not in upper_categories:
                    upper_categories.append(pair["Target"])

            a1 = upper_categories[0] if len(upper_categories) > 0 else "áo sơ mi"
            a2 = upper_categories[1] if len(upper_categories) > 1 else "áo thun trơn"

            tasks.append(worker_wrapper("Upper-body", f"{a1} phối hợp", "Lựa chọn áo phối số 1"))
            tasks.append(worker_wrapper("Upper-body", f"{a2} lịch sự", "Lựa chọn áo phối số 2"))

            tasks.append(worker_wrapper("Lower-body", ai_lower, "Sản phẩm bổ trợ bên dưới"))
            tasks.append(worker_wrapper("Lower-body", f"{safe_prod_name} dáng suông", "Giải pháp quần thay thế"))

        # NHÁNH FALLBACK: Dành cho Váy (Dress) / Set đồ (Full-body) hoặc Unknown
        else:
            tasks.append(worker_wrapper("Upper-body", ai_upper, f"Gợi ý áo phù hợp với {safe_prod_name}"))
            tasks.append(worker_wrapper("Lower-body", ai_lower, f"Gợi ý quần/váy phù hợp với {safe_prod_name}"))
            tasks.append(worker_wrapper("Upper-body", "áo khoác ngoài thời trang", "Áo khoác mặc ngoài"))
            tasks.append(worker_wrapper("Lower-body", "giày hoặc phụ kiện thời trang", "Phụ kiện đi kèm set đồ"))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        await queue.put(results)

    asyncio.create_task(producer_task())

    # ── STEP 5: Consumer Loop ──
    worker_results = []
    while True:
        try:
            item = await asyncio.wait_for(queue.get(), timeout=120)
        except asyncio.TimeoutError:
            logger.error("[PersonalizedRec] Consumer loop timed out after 120s")
            yield A2UIChunk(
                a2ui={"type": "a2ui_error",
                      "data": {"message": "Quá thời gian chờ gợi ý, vui lòng thử lại."}}
            )
            break
        if isinstance(item, list):
            worker_results = item
            queue.task_done()
            break
        # Lan truyền error chunk hoặc progress chunk về FE
        if hasattr(item, 'a2ui') and isinstance(item.a2ui, dict):
            if item.a2ui.get("type") == "a2ui_error":
                logger.warning("[PersonalizedRec] Worker error chunk: %s", item.a2ui.get("data"))
        yield item
        queue.task_done()

    # ── STEP 6: Tạo cấu trúc tổng hợp kết quả cuối cùng ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {"statusText": "⭐ AI đang hoàn thiện gói gợi ý tổng hợp...", "progressPercent": 90}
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

    yield A2UIChunk(
        a2ui={
            "type": "a2ui_outfit_recommendation",
            "data": final_result.model_dump(by_alias=True)
        })

    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {"statusText": "🎉 Xong! Bộ gợi ý phối đồ đã được hiển thị mượt mà.", "progressPercent": 100}
        })
