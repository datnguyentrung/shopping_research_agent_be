import asyncio
import json
import logging
import os
import re
from typing import Optional, AsyncGenerator
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from app.services.agent_ops.decorators import operation

from app.schemas.ui_chunks import A2UIChunk
from app.repositories.user_style_repository import UserStyleRepository
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_span_attributes
from app.services.graph.graph_tracking_service import GraphTrackingService
from app.services.llm.generate_optimized_search_query_service import analyze_and_formulate_query
from app.services.search.search_service import run_parallel_searches
from app.services.search.reranker_service import rank_products_with_llm_stream
from app.schemas.product_schemas import CapturedData
from app.schemas.recommendation_schemas import (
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
    },
    "Other": {
        "giày", "dép", "sneaker", "boot", "shoes", "sandal", "loafer",
        "túi", "bag", "handbag", "backpack", "tote", "crossbody",
        "kính", "sunglasses", "eyewear", "glasses",
        "đồng hồ", "watch",
        "trang sức", "jewelry", "necklace", "bracelet", "ring", "earring", "hovast",
        "thắt lưng", "belt",
        "mũ", "hat", "cap", "beanie",
        "scarf", "khăn", "cà vạt", "tie",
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
    """Xác định category từ tên sản phẩm bằng heuristic có Word Boundaries."""
    n = name.lower()

    # Hàm helper để check exact word, tránh substring match (ví dụ: 'bag' trong 'jbagy')
    def has_keyword(kw_set):
        return any(re.search(rf'\b{kw}\b', n) for kw in kw_set)

    # 1. Check các trang phục chính (Upper/Lower/Full) TRƯỚC
    if has_keyword(_CATEGORY_HINTS["Full-body"]):
        return "Full-body"
    if has_keyword(_CATEGORY_HINTS["Upper-body"]):
        return "Upper-body"
    if has_keyword(_CATEGORY_HINTS["Lower-body"]):
        return "Lower-body"

    # 2. Check phụ kiện (Other) SAU CÙNG để tránh từ lóng (như 'túi' hộp của áo vest)
    if has_keyword(_CATEGORY_HINTS["Other"]):
        return "Other"

    return None

# ─────────────────────────────────────────────
# CORE: search + rerank cho một category
# ─────────────────────────────────────────────
@operation(name="FetchRankedOutfitProducts")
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
    set_agentops_chat_context(
        session_id=trace_id,
        phase="OUTFIT_RECOMMENDATION_SEARCH",
        chat_message=query,
        extra={
            "agentops.workflow": "OutfitRecommendationWorkflow",
            "outfit.target_category": target_category,
            "outfit.search_query": query,
        },
    )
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
        raw_pid = p_dict.get("product_id") or p_dict.get("productId")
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
            raw_pid = p_dict.get("product_id") or p_dict.get("productId")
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
@operation(name="GetPersonalizedOutfitRecommendations")
async def get_personalized_outfit_recommendations_stream(
        db: AsyncSession,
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
    set_agentops_chat_context(
        session_id=trace_id,
        phase="OUTFIT_RECOMMENDATION",
        chat_message=product_name,
        extra={
            "agentops.workflow": "OutfitRecommendationWorkflow",
            "shopping.user_id": user_id or "guest",
            "product_name": product_name,
        },
    )
    apply_agentops_span_attributes(operation_name="PersonalizedOutfitRecommendation")

    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {"statusText": "🧠 AI đang phân tích vóc dáng và phong cách của bạn...", "progressPercent": 25}
        }
    )

    # ── STEP 1: Lấy Top Styles & Gọi GraphRAG theo sản phẩm mục tiêu ──
    repo = UserStyleRepository(db)
    top_styles = await repo.get_top_3_style_by_user_id(user_id)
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

    # ==========================================
    # CƠ CHẾ BẢO VỆ: SANITIZE LLM OUTPUT
    # ==========================================
    def _clean_llm_keyword(kw: str | None) -> str | None:
        if not kw:
            return None
        kw_clean = str(kw).strip().lower()
        # Danh sách các rác LLM hay nhét vào
        if kw_clean in ["", "n/a", "none", "null", "không", "không có", "undefined", "unknown"]:
            return None
        return str(kw).strip()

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

            res = await _fetch_ranked_products_stream(
                query=search_query, user_message=user_message, style_answers=style_answers,
                trace_id=f"{trace_id}_{cat.lower().replace('-', '_')}", target_category=cat,
                queue=queue,
                shared_seen_ids=global_seen_ids
            )
            return cat, res
        except Exception as e:
            logger.error(f"[PersonalizedRec] Lỗi nhánh {cat} ({search_query}): {str(e)}")
            await queue.put(A2UIChunk(
                a2ui={"type": "a2ui_error",
                      "data": {"category": cat, "message": f"Lỗi khi tìm sản phẩm {cat}: {str(e)}"}}
            ))
            return cat, []

    # Tái cấu trúc bộ định tuyến luồng Search theo đúng 3 category:
    #   Upper-body (áo), Lower-body (quần), Other (giày/túi/trang sức)
    async def producer_task():
        tasks = []

        # Áp dụng hàm bảo vệ ngay khi lấy data
        ai_upper = _clean_llm_keyword(ai_analysis.get("search_query_upper"))
        ai_lower = _clean_llm_keyword(ai_analysis.get("search_query_lower"))
        ai_other = _clean_llm_keyword(ai_analysis.get("search_query_other"))
        # ==========================================

        safe_prod_name = product_name if product_name else "trang phục của bạn"

        # Smart fallback dựa trên product_name / graph_knowledge
        def _fallback_upper():
            return ai_upper or (f"áo phối với {safe_prod_name}" if product_name else "áo thời trang")

        def _fallback_lower():
            return ai_lower or (f"quần phối với {safe_prod_name}" if product_name else "quần thời trang")

        def _fallback_other():
            if ai_other:
                return ai_other
            if product_name:
                return f"giày và phụ kiện phối với {safe_prod_name}"
            hint = style_names[0] if style_names else "thời trang"
            return f"giày và túi phong cách {hint}"

        if detected_category == "Upper-body":
            # ── 2 luồng Lower-body (quần) từ graph knowledge ──
            lower_categories = []
            for pair in graph_knowledge:
                if pair.get("CompanionMacro") == "Lower-body" and pair.get("Companion") not in lower_categories:
                    lower_categories.append(pair["Companion"])
                elif pair.get("TargetMacro") != "Upper-body" and pair.get("Target") not in lower_categories:
                    lower_categories.append(pair["Target"])

            q1 = lower_categories[0] if len(lower_categories) > 0 else "quần tây nam"
            q2 = lower_categories[1] if len(lower_categories) > 1 else "quần kaki nam"
            tasks.append(worker_wrapper("Lower-body", f"{q1} dáng đẹp phối cùng {safe_prod_name}",
                                        f"Lựa chọn ưu tiên số 1: phối với {safe_prod_name}."))
            tasks.append(worker_wrapper("Lower-body", f"{q2} thời trang phối {safe_prod_name}",
                                        f"Lựa chọn ưu tiên số 2: phong cách thay đổi khi phối cùng {safe_prod_name}."))

            # ── 1 luồng Upper-body (áo bổ sung) ──
            tasks.append(worker_wrapper("Upper-body", _fallback_upper(),
                                        f"Áo mặc lót bên trong, làm nền hoàn hảo cho {safe_prod_name}."))

            # ── 1 luồng Other (phụ kiện) ──
            tasks.append(worker_wrapper("Other", _fallback_other(),
                                        f"Giày, túi, trang sức hoàn thiện set đồ cùng {safe_prod_name}."))

        elif detected_category == "Lower-body":
            # ── 2 luồng Upper-body (áo) từ graph knowledge ──
            upper_categories = []
            for pair in graph_knowledge:
                if pair.get("CompanionMacro") == "Upper-body" and pair.get("Companion") not in upper_categories:
                    upper_categories.append(pair["Companion"])
                elif pair.get("TargetMacro") == "Upper-body" and pair.get("Target") not in upper_categories:
                    upper_categories.append(pair["Target"])

            a1 = upper_categories[0] if len(upper_categories) > 0 else "áo sơ mi"
            a2 = upper_categories[1] if len(upper_categories) > 1 else "áo thun trơn"
            tasks.append(worker_wrapper("Upper-body", f"{a1} phối hợp",
                                        "Lựa chọn áo phối số 1"))
            tasks.append(worker_wrapper("Upper-body", f"{a2} lịch sự",
                                        "Lựa chọn áo phối số 2"))

            # ── 1 luồng Lower-body (quần bổ sung) ──
            tasks.append(worker_wrapper("Lower-body", _fallback_lower(),
                                        "Sản phẩm bổ trợ bên dưới"))

            # ── 1 luồng Other (phụ kiện) ──
            tasks.append(worker_wrapper("Other", _fallback_other(),
                                        f"Giày, túi, trang sức hoàn thiện set đồ cùng {safe_prod_name}."))

        # NHÁNH FALLBACK: Dress / Full-body / Unknown
        else:
            tasks.append(worker_wrapper("Upper-body", _fallback_upper(),
                                        f"Gợi ý áo phù hợp với {safe_prod_name}"))
            tasks.append(worker_wrapper("Lower-body", _fallback_lower(),
                                        f"Gợi ý quần/váy phù hợp với {safe_prod_name}"))
            tasks.append(worker_wrapper("Other", _fallback_other(),
                                        f"Phụ kiện (giày, túi, trang sức) hoàn thiện set đồ cùng {safe_prod_name}"))
            tasks.append(worker_wrapper("Upper-body", "áo khoác ngoài thời trang",
                                        "Áo khoác mặc ngoài"))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await queue.put(results)
        except Exception:
            logger.exception("[PersonalizedRec] Failed to push sentinel to queue")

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

    # ── STEP 6: Gộp kết quả theo category ──
    # Gom tất cả worker results vào dict keyed by category.
    # Nếu có 2+ worker cùng category → lấy top 3 mỗi nhánh, dedup, gộp lại.
    from collections import defaultdict

    _TOP_N_PER_BRANCH = 3
    _MAX_MERGED = 6

    grouped: dict[str, list[CapturedData]] = defaultdict(list)
    for entry in worker_results:
        if isinstance(entry, Exception) or not entry:
            logger.error(f"[PersonalizedRec] Worker task crashed: {entry}", exc_info=True)
            continue
        cat, result = entry
        if result:
            grouped[cat].extend(result)

    list_personalize_recommend: list[PersonalizedRecommendationResponse] = []
    for cat, all_products in grouped.items():
        # Lấy top N sản phẩm từ mỗi sub-list (nếu có 2 nhánh cùng category)
        # rồi gộp lại, dedup bằng ID, giới hạn tổng MAX_MERGED
        # Vì các worker đã dùng shared_seen_ids nên gần như không trùng,
        # nhưng vẫn dedup phòng hờ.
        merged_ids: set[str] = set()
        merged: list[CapturedData] = []
        for p in all_products:
            p_dict = p.model_dump(by_alias=False) if hasattr(p, "model_dump") else p
            raw_pid = p_dict.get("product_id") or p_dict.get("productId")
            pid = str(raw_pid) if raw_pid is not None else ""
            if not pid:
                continue
            if pid in merged_ids:
                continue
            merged_ids.add(pid)
            merged.append(p)
            if len(merged) >= _MAX_MERGED:
                break

        if merged:
            try:
                list_personalize_recommend.append(PersonalizedRecommendationResponse(
                    product_category=ProductCategory(cat), products=merged,
                ))
            except ValueError:
                logger.warning("[PersonalizedRec] Unknown category '%s', skipping", cat)

    final_result = PersonalizedRecommendationResult(
        reason_recommend=graph_reasoning,
        personalized_recommendation_responses=list_personalize_recommend
    )

    logger.info(f"Final result:\n{json.dumps(final_result.model_dump(), indent=4, ensure_ascii=False)}")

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

