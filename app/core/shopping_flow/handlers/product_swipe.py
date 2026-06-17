import traceback
import asyncio  # [NEW] Import asyncio để chạy task ngầm
from typing import Optional, Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import FunctionTool

# [NEW] Import DB Session và Service chấm điểm
from app.core.database import SessionLocal
from app.services.graph.graph_tracking_service import GraphTrackingService
from app.services.style_scoring_service import StyleScoringService

from app.core.shopping_flow.ui_chunks import build_interactive_product_chunk
from app.core.shopping_flow.final_summary import generate_final_summary_with_llm
from app.memory.adk_state import ShoppingState
from app.models.ui_chunks import A2UIChunk, MessageChunk
from app.services.lite_llm.analyze_dislike_reason_service import analyze_dislike_reason

# Các từ khóa thay đổi ngữ cảnh tìm kiếm (giới tính, độ tuổi, loại hình)
_CONTEXT_SIGNALS = {
    "nam", "nữ", "bé", "trẻ em", "người lớn",
    "men", "women", "kids", "adult",
    "unisex", "nam giới", "nữ giới",
}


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


@FunctionTool
async def handle_product_swipe_action(
    decision: str,
    target_product: dict,
    reason: Optional[str] = None,
    context: CallbackContext = None  # Nhận context để đọc/ghi session_data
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
    # ADK chuẩn: dùng context.state (delta-aware) để đọc/ghi state
    session_data = {}
    if context and getattr(context, "state", None) is not None:
        session_data = context.state.to_dict()
    session_obj = getattr(context, "session", None)
    session_id = getattr(session_obj, "id", "unknown") if session_obj else "unknown"

    user_id = session_data.get("user_id")
    product_name = target_product.get("name", "")

    # Khởi tạo các mảng bổ trợ trong session nếu chưa có
    if "whitelist" not in session_data: session_data["whitelist"] = []
    if "blacklist" not in session_data: session_data["blacklist"] = []
    if "pending_products" not in session_data: session_data["pending_products"] = []
    if "preferred_keywords" not in session_data: session_data["preferred_keywords"] = []

    try:
        # ── XỬ LÝ KHI USER LIKE ──
        if decision == "like":
            session_data["whitelist"].append(target_product)

            if user_id and product_name:
                def _run_like_scoring():
                    with SessionLocal() as db:
                        StyleScoringService.update_user_style_score(
                            db=db, user_id=user_id, selected_options=[product_name], weight=1.0
                        )
                    GraphTrackingService.log_swipe_action(user_id=user_id, product_name=product_name, action="like")
                asyncio.create_task(asyncio.to_thread(_run_like_scoring))

            if context: _sync_state(session_data, context)
            return {
                "status": "success",
                "message": "Đã thêm sản phẩm vào danh sách yêu thích.",
                "action_taken": "like",
                "check_summary_trigger": True
            }

        # ── XỬ LÝ KHI USER DISLIKE ──
        elif decision == "dislike":
            session_data["blacklist"].append(target_product)

            if user_id and product_name and reason:
                def _run_dislike_scoring():
                    with SessionLocal() as db:
                        StyleScoringService.update_user_style_score(
                            db=db, user_id=user_id, selected_options=[product_name], weight=-1.0
                        )
                    GraphTrackingService.log_swipe_action(user_id=user_id, product_name=product_name, action="dislike", reason=reason)
                asyncio.create_task(asyncio.to_thread(_run_dislike_scoring))

            filtered_products = []
            pending_products = session_data.get("pending_products", [])

            if reason == "Giá quá cao":
                current_price = float(target_product.get("price_current", 0))
                for p in pending_products:
                    p_dict = p.model_dump(by_alias=False) if hasattr(p, "model_dump") else p
                    if current_price == 0 or float(p_dict.get("price_current", 0)) <= (current_price * 1.1):
                        filtered_products.append(p)
                session_data["pending_products"] = filtered_products

            elif reason == "Thương hiệu":
                bad_brand = target_product.get("brand", "").lower()
                for p in pending_products:
                    p_dict = p.model_dump(by_alias=False) if hasattr(p, "model_dump") else p
                    if not bad_brand or p_dict.get("brand", "").lower() != bad_brand:
                        filtered_products.append(p)
                session_data["pending_products"] = filtered_products

            elif reason and reason not in ["Không hợp phong cách", "Tính năng"]:
                # Gọi LLM phân tích lý do phức tạp
                analysis = await analyze_dislike_reason(reason)
                banned_keywords = analysis.get("banned_keywords", [])
                preferred_keywords = analysis.get("preferred_keywords", [])

                session_data["preferred_keywords"].extend(preferred_keywords)

                # Lọc theo từ khóa cấm
                for p in pending_products:
                    p_dict = p.model_dump(by_alias=False) if hasattr(p, "model_dump") else p
                    p_text = f"{p_dict.get('name', '')}".lower()
                    if not any(kw.lower() in p_text for kw in banned_keywords if kw.strip()):
                        filtered_products.append(p)
                session_data["pending_products"] = filtered_products

                # Kiểm tra xem có cần re-search đổi ngữ cảnh không
                base_kw = session_data.get("vi_keyword") or session_data.get("original_keyword") or ""
                if _keywords_change_context(preferred_keywords, base_kw) and preferred_keywords:
                    new_keyword = _build_new_keyword(base_kw, preferred_keywords)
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
                "remaining_pending_count": len(session_data["pending_products"]),
                "check_summary_trigger": True
            }

    except Exception as exc:
        traceback.print_exc()
        return {"status": "error", "message": str(exc)}