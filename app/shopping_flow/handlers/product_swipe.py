import json
import traceback
import asyncio
import logging
from typing import Optional, Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import FunctionTool
from app.services.agent_ops.decorators import trace, agent, operation, tool

from app.core.database import AsyncSessionLocal
from app.services.graph.graph_tracking_service import GraphTrackingService
from app.services.style_scoring_service import StyleScoringService
from app.services import redis_service

from app.shopping_flow.ui_chunks import build_interactive_product_chunk
from app.shopping_flow.final_summary import generate_final_summary_with_llm
from app.agents.state import ShoppingState
from app.schemas.ui_chunks import A2UIChunk, MessageChunk
from app.services.llm.analyze_dislike_reason_service import analyze_dislike_reason
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_span_attributes, apply_agentops_wrapper_span_attributes

logger = logging.getLogger(__name__)

# Các từ khóa thay đổi ngữ cảnh tìm kiếm (giới tính, độ tuổi, loại hình)
_CONTEXT_SIGNALS = {
    "nam", "nữ", "bé", "trẻ em", "người lớn",
    "men", "women", "kids", "adult",
    "unisex", "nam giới", "nữ giới",
}


def _normalize_to_snake_case(data: dict) -> dict:
    """Convert camelCase keys from frontend to snake_case for DB storage."""
    mapping = {
        "productId": "product_id",
        "productName": "product_name",
        "productUrl": "product_url",
        "imageUrl": "image_url",
        "mainImage": "main_image",
        "priceCurrent": "price_current",
        "priceOriginal": "price_original",
        "ratingStar": "rating_star",
        "ratingCount": "rating_count",
        "soldCount": "sold_count",
        "shopName": "shop_name",
        "shopLocation": "shop_location",
        "shopId": "shop_id",
    }
    result = {}
    for k, v in data.items():
        snake_key = mapping.get(k, k)
        if isinstance(v, dict):
            result[snake_key] = _normalize_to_snake_case(v)
        elif isinstance(v, list):
            result[snake_key] = [_normalize_to_snake_case(item) if isinstance(item, dict) else item for item in v]
        else:
            result[snake_key] = v
    return result


def _sync_state(session_data: dict, context: CallbackContext):
    """Đẩy thay đổi từ local dict vào context.state (delta-aware)."""
    if context and getattr(context, "state", None) is not None:
        context.state.update(session_data)


def _keywords_change_context(preferred_keywords: list[str], state: ShoppingState) -> bool:
    """
    Kiểm tra xem preferred_keywords có thay đổi ngữ cảnh tìm kiếm không.
    Nếu user nói 'cho nam' thì cần re-search, không chỉ filter.
    """
    if not preferred_keywords:
        return False
    for kw in preferred_keywords:
        if any(signal in kw.lower() for signal in _CONTEXT_SIGNALS):
            return True
    return False


def _build_new_keyword(state: ShoppingState, preferred_keywords: list[str]) -> str:
    """
    Ghép keyword mới từ vi_keyword gốc + preferred_keywords của user.
    VD: "áo khoác" + ["nam", "áo khoác nam"] → "áo khoác nam"
    """
    base = (state.get("vi_keyword") or state.get("original_keyword") or "").strip()

    # Lấy keyword preferred ngắn gọn nhất (tránh lặp)
    best_preferred = min(preferred_keywords, key=len) if preferred_keywords else ""

    # Nếu preferred đã bao gồm base thì dùng preferred luôn
    if base.lower() in best_preferred.lower():
        return best_preferred.strip()

    return f"{base} {best_preferred}".strip()

@operation(name="ProcessProductSwipeFastPath")
async def adk_product_swipe_node(state: ShoppingState):
    action = state.get("hidden_action")
    data = state.get("hidden_payload")
    session_id = state.get("session_id", "unknown")

    set_agentops_chat_context(
        session_id=session_id,
        phase=state.get("phase", "PRODUCT_SWIPE"),
        hidden_action=action,
        extra={"agentops.workflow": "ShoppingChatWorkflow"},
    )
    apply_agentops_wrapper_span_attributes(
        tool_name="adk_product_swipe_node",
        operation_name="ProcessProductSwipeFastPath",
    )

    logger.info(f"[SWIPE-NODE] ENTER | action={action}, data_type={type(data).__name__}, session_id={session_id}")

    if action != "PRODUCT_FEEDBACK":
        logger.info(f"[SWIPE-NODE] action != PRODUCT_FEEDBACK, yielding state_update and returning")
        yield {"state_update": state}
        return

    # THÊM 4 DÒNG NÀY Ở ĐÂY: Khởi tạo các mảng bổ trợ nếu chưa có
    if "whitelist" not in state: state["whitelist"] = []
    if "blacklist" not in state: state["blacklist"] = []
    if "pending_product_ids" not in state: state["pending_product_ids"] = []
    if "preferred_keywords" not in state: state["preferred_keywords"] = []

    logger.info(f"[SWIPE-NODE] Arrays init | whitelist={len(state['whitelist'])}, blacklist={len(state['blacklist'])}, pending={len(state['pending_product_ids'])}, preferred_kw={state.get('preferred_keywords')}")

    try:
        if isinstance(data, dict):
            decision = data.get("decision", "").lower()

            logger.info(f"[SWIPE-NODE] data is dict | decision='{decision}', data keys={list(data.keys())[:10]}")

            # Lấy thông tin sản phẩm để trích xuất từ khóa tính điểm
            target_product = data.get("product", {})
            pid_from_fe = str(data.get("productId", ""))

            if not target_product and ("productId" in data or "product_id" in data):
                pid = str(data.get("productId") or data.get("product_id"))
                target_product = await redis_service.get_cached_product(session_id, pid) or {}

            if pid_from_fe:
                clean_pending = [pid for pid in state.get("pending_product_ids", []) if pid != pid_from_fe]
                state["pending_product_ids"] = clean_pending

            product_name = target_product.get("name", "") if isinstance(target_product, dict) else getattr(
                target_product, "name", "")
            user_id = state.get("user_id")

            if decision == "like":
                logger.info(f"[SWIPE-NODE] LIKE branch | product_name={product_name[:60]}")
                # Chỉ lưu product_id (string) vào whitelist, giảm size state
                like_pid = str(data.get("productId") or data.get("product_id") or "")
                if like_pid and like_pid not in state["whitelist"]:
                    state["whitelist"].append(like_pid)

                # ── [NEW] ĐIỂM CỘNG (+1.0) KHI KHÁCH LIKE ──
                if user_id and product_name:
                    async def _run_like_scoring():
                        async with AsyncSessionLocal() as db:
                            await StyleScoringService.update_user_style_score(
                                db=db, user_id=user_id, selected_options=[product_name], weight=1.0
                            )

                        # ĐẨY NEO4J RA LUỒNG RIÊNG ĐỂ KHÔNG BLOCK FASTAPI
                        await asyncio.to_thread(
                            GraphTrackingService.log_swipe_action,
                            user_id=user_id, product_name=product_name, action="like"
                        )

                    asyncio.create_task(_run_like_scoring())

                # ── 2% ── Ghi nhận lựa chọn "thích"
                yield A2UIChunk(
                    a2ui={
                        "type": "a2ui_processing_status",
                        "data": {
                            "statusText": f"❤️ Ghi nhận bạn thích sản phẩm này. Trong kho của mình rồi!",
                            "progressPercent": 2,
                        },
                    }
                )
            elif decision == "dislike":
                logger.info(f"[SWIPE-NODE] DISLIKE branch | reason={data.get('reason', 'N/A')}, product_name={product_name[:60]}")
                # Chỉ lưu product_id (string) vào blacklist
                dislike_pid = str(data.get("productId") or data.get("product_id") or "")
                if dislike_pid and dislike_pid not in state["blacklist"]:
                    state["blacklist"].append(dislike_pid)
                reason = data.get("reason", "")
                # rejected_product = data.get("product", {})

                # ── [NEW] ĐIỂM TRỪ (-1.0) KHI KHÁCH DISLIKE DO LỖI STYLE ──
                # Chỉ phạt trừ điểm phong cách nếu khách thực sự không thích phong cách đó.
                if user_id and product_name and reason:
                    async def _run_dislike_scoring():
                        async with AsyncSessionLocal() as db:
                            await StyleScoringService.update_user_style_score(
                                db=db, user_id=user_id, selected_options=[product_name], weight=-1.0
                            )

                        # ĐẨY NEO4J RA LUỒNG RIÊNG ĐỂ KHÔNG BLOCK FASTAPI
                        await asyncio.to_thread(
                            GraphTrackingService.log_swipe_action,
                            user_id=user_id, product_name=product_name, action="dislike", reason=reason
                        )

                    asyncio.create_task(_run_dislike_scoring())

                if reason and state.get("pending_product_ids"):
                    original_count = len(state["pending_product_ids"])

                    # ── 3% ── Ghi nhận lý do từ chối
                    yield A2UIChunk(
                        a2ui={
                            "type": "a2ui_processing_status",
                            "data": {
                                "statusText": f"👎 Ghi nhận: Bạn không thích vì '{reason}'. Đang phân tích...",
                                "progressPercent": 3,
                            },
                        }
                    )

                    filtered_products = []

                    if reason == "Giá quá cao":
                        # ── 8% ── Lọc giá
                        yield A2UIChunk(
                            a2ui={
                                "type": "a2ui_processing_status",
                                "data": {
                                    "statusText": "📊 Đang lọc sản phẩm với giá thấp hơn...",
                                    "progressPercent": 8,
                                },
                            }
                        )
                        current_price = float(target_product.get("price_current", 0)) if target_product else 0
                        # Lấy batch chi tiết từ Redis để filter
                        all_pending = state.get("pending_product_ids", [])
                        all_pending_data = await redis_service.get_cached_products_batch(session_id, all_pending)
                        filtered_ids = []
                        for pid, p_dict in zip(all_pending, all_pending_data):
                            if p_dict is None:
                                filtered_ids.append(pid)
                                continue
                            if current_price == 0 or float(p_dict.get("price_current", 0)) <= (current_price * 1.1):
                                filtered_ids.append(pid)
                        filtered_products = filtered_ids

                    elif reason == "Thương hiệu":
                        # ── 8% ── Lọc thương hiệu
                        yield A2UIChunk(
                            a2ui={
                                "type": "a2ui_processing_status",
                                "data": {
                                    "statusText": "🏷️ Đang bỏ các sản phẩm từ thương hiệu này...",
                                    "progressPercent": 8,
                                },
                            }
                        )
                        bad_brand = target_product.get("brand", "").lower() if target_product else ""
                        all_pending = state.get("pending_product_ids", [])
                        all_pending_data = await redis_service.get_cached_products_batch(session_id, all_pending)
                        filtered_ids = []
                        for pid, p_dict in zip(all_pending, all_pending_data):
                            if p_dict is None:
                                filtered_ids.append(pid)
                                continue
                            if not bad_brand or p_dict.get("brand", "").lower() != bad_brand:
                                filtered_ids.append(pid)
                        filtered_products = filtered_ids

                    elif reason == "Khác" or reason not in ["Không hợp phong cách", "Tính năng"]:
                        # ── 6% ── Chuẩn bị phân tích lý do
                        yield A2UIChunk(
                            a2ui={
                                "type": "a2ui_processing_status",
                                "data": {
                                    "statusText": "🔍 AI đang bóc tách từ khóa cần tránh từ lý do của bạn...",
                                    "progressPercent": 6,
                                },
                            }
                        )

                        # ── 12% ── Gọi LLM phân tích lý do
                        yield A2UIChunk(
                            a2ui={
                                "type": "a2ui_processing_status",
                                "data": {
                                    "statusText": "💭 AI đang suy ngẫm: Để tìm sản phẩm tốt hơn, cần tránh những gì?...",
                                    "progressPercent": 12,
                                },
                            }
                        )

                        analysis = await analyze_dislike_reason(reason)
                        banned_keywords = analysis.get("banned_keywords", [])
                        preferred_keywords = analysis.get("preferred_keywords", [])

                        if not state.get("preferred_keywords"):
                            state["preferred_keywords"] = []
                        state["preferred_keywords"].extend(preferred_keywords)

                        # ── 18% ── Lọc sản phẩm dựa trên từ khóa cấm
                        yield A2UIChunk(
                            a2ui={
                                "type": "a2ui_processing_status",
                                "data": {
                                    "statusText": f"🚫 Loại bỏ sản phẩm chứa: {', '.join(banned_keywords[:3])}...",
                                    "progressPercent": 18,
                                },
                            }
                        )

                        all_pending = state.get("pending_product_ids", [])
                        all_pending_data = await redis_service.get_cached_products_batch(session_id, all_pending)
                        filtered_ids = []
                        for pid, p_dict in zip(all_pending, all_pending_data):
                            if p_dict is None:
                                filtered_ids.append(pid)
                                continue
                            p_text = f"{p_dict.get('name', '')}".lower()
                            is_banned = any(kw.lower() in p_text for kw in banned_keywords if kw.strip())
                            if not is_banned:
                                filtered_ids.append(pid)
                        filtered_products = filtered_ids

                        needs_research = _keywords_change_context(preferred_keywords, state)
                        if needs_research and preferred_keywords:
                            # ── 22% ── Bắt đầu tìm kiếm lại
                            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                                  "data": {
                                                      "statusText": f"🔄 Tiêu chí thay đổi: '{preferred_keywords[0]}'. Tìm kiếm lại...",
                                                      "progressPercent": 22}})

                            new_keyword = _build_new_keyword(state, preferred_keywords)
                            state["vi_keyword"] = new_keyword

                            from app.shopping_flow.phase_utils import search_and_prepare_stream

                            # ── 38% ── Gọi API song song với từ khóa mới
                            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                                  "data": {
                                                      "statusText": f"🔍 Lục lọi kho hàng với tiêu chí mới: '{new_keyword}'...",
                                                      "progressPercent": 38}})

                            new_product_ids, new_products = await search_and_prepare_stream(
                                final_search_keyword=new_keyword,
                                user_message=new_keyword,
                                answers=state.get("answers", []),
                                trace_id=session_id,
                                session_id=session_id,
                            )
                            state["raw_product_ids"] = new_product_ids

                            interacted_ids = set(state.get("whitelist", []) + state.get("blacklist", []))

                            # ── 52% ── Bắt đầu xếp hạng
                            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                                  "data": {"statusText": "⭐ AI đang chấm điểm ứng viên mới...",
                                                           "progressPercent": 52}})

                            new_pending_ids = []
                            prod_count = 0
                            for prod in new_products:
                                prod_count += 1
                                p_dict = prod.model_dump(by_alias=False) if hasattr(prod, "model_dump") else prod
                                pid = str(p_dict.get("product_id") or p_dict.get("productId", ""))
                                if pid not in interacted_ids:
                                    new_pending_ids.append(pid)
                                # Dynamic progress
                                if prod_count % 3 == 0:
                                    progress = min(78, 52 + (prod_count // 3))
                                    yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                                          "data": {
                                                              "statusText": f"📦 Đã sắp xếp {prod_count} sản phẩm...",
                                                              "progressPercent": progress}})

                            state["pending_product_ids"] = new_pending_ids
                            filtered_products = new_pending_ids

                            # ── 88% ── Hoàn tất re-search
                            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                                  "data": {"statusText": "✅ Cập nhật danh sách thành công!",
                                                           "progressPercent": 88}})
                    else:
                        filtered_products = state.get("pending_product_ids", [])

                    if not filtered_products and state.get("pending_product_ids"):
                        filtered_products = state.get("pending_product_ids", [])

                    if filtered_products:
                        state["pending_product_ids"] = filtered_products

                    if len(filtered_products) < original_count:
                        dropped = original_count - len(filtered_products)

                        # ── 25% (nếu không phải re-search) ── Báo cáo loại bỏ
                        if not state.get("preferred_keywords"):
                            yield A2UIChunk(
                                a2ui={
                                    "type": "a2ui_processing_status",
                                    "data": {
                                        "statusText": f"✓ Loại bỏ {dropped} sản phẩm không phù hợp.",
                                        "progressPercent": 25,
                                    },
                                }
                            )
        else:
            logger.warning(f"[SWIPE-NODE] data is NOT a dict! type={type(data).__name__}, value={str(data)[:300]}. Skipping like/dislike processing.")

        total_swipes = len(state.get("whitelist", [])) + len(state.get("blacklist", []))

        logger.info(f"[SWIPE-NODE] Exit check | whitelist={len(state.get('whitelist',[]))}, blacklist={len(state.get('blacklist',[]))}, total_swipes={total_swipes}, pending={len(state.get('pending_product_ids',[]))}")
        logger.info(f"[SWIPE-NODE] Condition: >=5 like? {len(state.get('whitelist',[]))>=5}, >=5 total? {total_swipes>=5}, <1 pending? {len(state.get('pending_product_ids',[]))<1}")

        # Kiểm tra điều kiện kết thúc vòng Swipe
        if len(state["whitelist"]) >= 5 or total_swipes >= 5 or len(state["pending_product_ids"]) < 1:
            if not state["whitelist"]:
                logger.info(f"[SWIPE-NODE] → DONE (no whitelist). Ending swipe.")
                yield MessageChunk(
                    content="Có vẻ bạn chưa ưng ý sản phẩm nào trong lô này. Hãy thử ấn Bắt đầu mới và mô tả lại nhu cầu cụ thể hơn nhé!")
                yield A2UIChunk(a2ui={"type": "a2ui_done", "data": {}})

                state["phase"] = "DONE"
                yield {"state_update": state}
                return

            state["phase"] = "FINAL_SUMMARY"
            logger.info(f"[SWIPE-NODE] → FINAL_SUMMARY (whitelist={len(state['whitelist'])}). Generating report...")

            # ── 32% ── BÁO CÁO TỔNG HỢP
            yield A2UIChunk(a2ui={"type": "a2ui_processing_status", "data": {
                "statusText": f"📋 Bạn thích {len(state['whitelist'])} sản phẩm. Bắt đầu tổng hợp báo cáo...",
                "progressPercent": 32}})

            # ── 42% ── Thu thập thông tin chi tiết
            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                  "data": {"statusText": "📊 Đang tập hợp thông tin chi tiết các mẫu bạn đã chọn...",
                                           "progressPercent": 42}})

            # ── 52% ── Nạp vào hệ thống phân tích
            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                  "data": {"statusText": "🧠 Đang nạp dữ liệu vào hệ thống phân tích AI...",
                                           "progressPercent": 52}})

            # ── 62% ── Phân tích đối chiếu
            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                  "data": {"statusText": "🔍 AI đang phân tích đối chiếu các mẫu...",
                                           "progressPercent": 62}})

            # Fetch chi tiết whitelist từ Redis cho final summary
            whitelist_ids = state.get("whitelist", [])
            whitelist_products = await redis_service.get_cached_products_batch(session_id, whitelist_ids)

            final_chunks = generate_final_summary_with_llm(
                whitelist=whitelist_products,
                original_keyword=state.get("vi_keyword", ""),
                pending_product_ids=state.get("pending_product_ids", []),
                session_id=session_id,
                progress_offset=62,
            )

            full_summary_text = ""
            async for chunk in final_chunks:
                # ĐƠN GIẢN HÓA: giống code cũ hoàn toàn
                if isinstance(chunk, MessageChunk):
                    full_summary_text += chunk.content
                yield chunk  # yield tất cả, không filter

            # Lưu toàn bộ báo cáo AI vào lịch sử
            if "chat_history" not in state:
                state["chat_history"] = []

            if full_summary_text:
                state["chat_history"].append({
                    "role": "assistant",
                    "content": full_summary_text.strip()
                })

            # ── 88% ── Hoàn thiện chi tiết
            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                  "data": {"statusText": "✍️ Đang hoàn thiện chi tiết báo cáo...",
                                           "progressPercent": 88}})

            # ── 94% ── Chuẩn bị trả về
            yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                                  "data": {"statusText": "📤 Đang chuẩn bị kết quả cuối cùng...",
                                           "progressPercent": 94}})

            # ── 100% ── Hoàn tất
            yield A2UIChunk(a2ui={"type": "a2ui_done", "data": {}})

            state["phase"] = "DONE"
            yield {"state_update": state}
            return

        # Nếu chưa đủ điều kiện, đẩy sản phẩm tiếp theo lên UI
        if state["pending_product_ids"]:
            next_pid = state["pending_product_ids"].pop(0)
            # Lấy chi tiết từ Redis cache
            next_prod = await redis_service.get_cached_product(session_id, next_pid)
            if not next_prod:
                logger.error(f"[SWIPE-NODE] MISS: product {next_pid} not found in Redis cache!")
                yield {"state_update": state}
                return
            prod_name = next_prod.get("name", "")
            logger.info(f"[SWIPE-NODE] → Show next product | remaining_pending={len(state['pending_product_ids'])}, name={prod_name}")
            # ── 1% ── Hiển thị sản phẩm tiếp theo
            yield A2UIChunk(
                a2ui={
                    "type": "a2ui_processing_status",
                    "data": {
                        "statusText": "👉 Sản phẩm tiếp theo...",
                        "progressPercent": 1,
                    },
                }
            )
            yield build_interactive_product_chunk(next_prod)

    except Exception as exc:
        logger.error(f"[SWIPE-NODE] EXCEPTION: {exc}", exc_info=True)
        traceback.print_exc()
        yield MessageChunk(content="Đã có lỗi xảy ra trong quá trình lọc sản phẩm.")
        state["phase"] = "ERROR"

    logger.info(f"[SWIPE-NODE] FINAL yield state_update | phase={state.get('phase')}, pending={len(state.get('pending_product_ids',[]))}, whitelist={len(state.get('whitelist',[]))}")
    yield {"state_update": state}


@FunctionTool
@operation(name="HandleProductSwipeAction")
async def handle_product_swipe_action(
    decision: str,
    target_product: dict,
    reason: Optional[str] = None,
    context: CallbackContext = None
) -> dict[str, Any]:
    """
    Xử lý phản hồi (Like/Dislike/Swipe) của người dùng đối với một sản phẩm cụ thể.
    Dùng tool này khi người dùng nhấn Thích, Không thích hoặc đưa ra lý do chê/khen sản phẩm.

    Args:
        decision: Lựa chọn của người dùng, nhận giá trị 'like' hoặc 'dislike'.
        target_product: Thông tin chi tiết của sản phẩm đang được tương tác.
        reason: Lý do từ chối nếu decision là 'dislike' (Ví dụ: 'Giá quá cao', 'Thương hiệu', hoặc lý do tự do).
    """
    # 1. Lấy dữ liệu Session hiện tại từ ADK CallbackContext
    session_data = {}
    if context and getattr(context, "state", None) is not None:
        session_data = context.state.to_dict()
    session_obj = getattr(context, "session", None)
    session_id = getattr(session_obj, "id", "unknown") if session_obj else "unknown"

    set_agentops_chat_context(
        session_id=session_id,
        phase=session_data.get("phase", "PRODUCT_SWIPE"),
        extra={"agentops.workflow": "ShoppingChatWorkflow"},
    )
    apply_agentops_span_attributes(
        tool_name="handle_product_swipe_action",
        operation_name="tool.handle_product_swipe_action",
    )

    # Chặn LLM gọi thừa: kết quả swipe là data cứng cho UI
    if context and hasattr(context, "actions"):
        context.actions.skip_summarization = True

    user_id = session_data.get("user_id")
    product_name = target_product.get("name", "")

    # Khởi tạo các mảng bổ trợ trong session nếu chưa có
    if "whitelist" not in session_data: session_data["whitelist"] = []
    if "blacklist" not in session_data: session_data["blacklist"] = []
    if "pending_product_ids" not in session_data: session_data["pending_product_ids"] = []
    if "preferred_keywords" not in session_data: session_data["preferred_keywords"] = []

    try:
        # ── XỬ LÝ KHI USER LIKE ──
        if decision == "like":
            like_pid = str(target_product.get("productId") or target_product.get("product_id") or "")
            if like_pid and like_pid not in session_data["whitelist"]:
                session_data["whitelist"].append(like_pid)

            if user_id and product_name:
                async def _run_like_scoring():
                    async with AsyncSessionLocal() as db:
                        await StyleScoringService.update_user_style_score(
                            db=db, user_id=user_id, selected_options=[product_name], weight=1.0
                        )
                    GraphTrackingService.log_swipe_action(user_id=user_id, product_name=product_name, action="like")
                asyncio.create_task(_run_like_scoring())

            if context: _sync_state(session_data, context)
            return {
                "status": "success",
                "message": "Đã thêm sản phẩm vào danh sách yêu thích.",
                "action_taken": "like",
                "check_summary_trigger": True
            }

        # ── XỬ LÝ KHI USER DISLIKE ──
        elif decision == "dislike":
            dislike_pid = str(target_product.get("productId") or target_product.get("product_id") or "")
            if dislike_pid and dislike_pid not in session_data["blacklist"]:
                session_data["blacklist"].append(dislike_pid)

            if user_id and product_name and reason:
                async def _run_dislike_scoring():
                    async with AsyncSessionLocal() as db:
                        await StyleScoringService.update_user_style_score(
                            db=db, user_id=user_id, selected_options=[product_name], weight=-1.0
                        )
                    GraphTrackingService.log_swipe_action(user_id=user_id, product_name=product_name, action="dislike", reason=reason)
                asyncio.create_task(_run_dislike_scoring())

            filtered_ids = []
            pending_ids = session_data.get("pending_product_ids", [])
            # Lấy batch chi tiết từ Redis để filter (giống fast-path)
            pending_batch = await redis_service.get_cached_products_batch(session_id, pending_ids)

            if reason == "Giá quá cao":
                current_price = float(target_product.get("price_current", 0))
                for pid, p_dict in zip(pending_ids, pending_batch):
                    if p_dict is None:
                        filtered_ids.append(pid)
                        continue
                    if current_price == 0 or float(p_dict.get("price_current", 0)) <= (current_price * 1.1):
                        filtered_ids.append(pid)
                session_data["pending_product_ids"] = filtered_ids

            elif reason == "Thương hiệu":
                bad_brand = target_product.get("brand", "").lower() if target_product else ""
                for pid, p_dict in zip(pending_ids, pending_batch):
                    if p_dict is None:
                        filtered_ids.append(pid)
                        continue
                    if not bad_brand or p_dict.get("brand", "").lower() != bad_brand:
                        filtered_ids.append(pid)
                session_data["pending_product_ids"] = filtered_ids

            elif reason and reason not in ["Không hợp phong cách", "Tính năng"]:
                # Gọi LLM phân tích lý do phức tạp
                analysis = await analyze_dislike_reason(reason)
                banned_keywords = analysis.get("banned_keywords", [])
                preferred_keywords = analysis.get("preferred_keywords", [])

                session_data["preferred_keywords"].extend(preferred_keywords)

                # Lọc theo từ khóa cấm
                for pid, p_dict in zip(pending_ids, pending_batch):
                    if p_dict is None:
                        filtered_ids.append(pid)
                        continue
                    p_text = f"{p_dict.get('name', '')}".lower()
                    if not any(kw.lower() in p_text for kw in banned_keywords if kw.strip()):
                        filtered_ids.append(pid)
                session_data["pending_product_ids"] = filtered_ids

                # Kiểm tra xem có cần re-search đổi ngữ cảnh không
                needs_research = _keywords_change_context(preferred_keywords, session_data)
                if needs_research and preferred_keywords:
                    new_keyword = _build_new_keyword(session_data, preferred_keywords)
                    session_data["vi_keyword"] = new_keyword

                    # Trả tín hiệu về cho Orchestrator biết cần chạy lại flow tìm kiếm lớn
                    if context: _sync_state(session_data, context)
                    return {
                        "status": "success",
                        "action_taken": "dislike_and_trigger_research",
                        "new_keyword": new_keyword,
                        "message": f"Lý do đổi ngữ cảnh. Cần tìm kiếm lại với từ khóa mới: {new_keyword}"
                    }

            if context: _sync_state(session_data, context)
            return {
                "status": "success",
                "action_taken": "dislike_filtered",
                "remaining_pending_count": len(session_data["pending_product_ids"]),
                "check_summary_trigger": True
            }

    except Exception as exc:
        traceback.print_exc()
        return {"status": "error", "message": str(exc)}


