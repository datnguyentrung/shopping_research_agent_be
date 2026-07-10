import random
import traceback
import uuid
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import FunctionTool
from app.services.agent_ops.decorators import trace, agent, operation, tool

from app.shopping_flow.phase_utils import (
    build_attribute_questions,
    get_child_categories,
    search_and_prepare_stream,
)
from app.shopping_flow.progress_queue import push
from app.agents.state import ShoppingState
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_span_attributes


def _build_search_keyword_from_session(state: ShoppingState, extra_terms: list[str] | None = None) -> str:
    """
    Ghép keyword tìm kiếm từ:
    - vi_keyword: từ khóa gốc user nhập ("áo khoác")
    - extra_terms: các attribute options user đã chọn (nếu có)
    KHÔNG ghép leaf_category_name vì đó là internal label DB.
    """
    base = (state.get("vi_keyword") or state.get("original_keyword") or "").strip()
    terms = [base] + (extra_terms or [])
    return " ".join(filter(None, terms)).strip()


def _get_user_message_from_session(state: ShoppingState) -> str:
    """
    Lấy user_message có ngữ cảnh đầy đủ hoàn toàn từ State.
    """
    current_message = state.get("current_message", "").strip()
    if current_message:
        return current_message
    return (state.get("original_keyword") or "").strip()


def _sync_state_to_context(session_data: dict, context: CallbackContext):
    """Đẩy toàn bộ thay đổi từ local dict vào context.state (delta-aware)."""
    if context and getattr(context, "state", None) is not None:
        context.state.update(session_data)


@FunctionTool
@operation(name="HandleCategoryDrilldown")
async def category_drilldown_handler(
        action: str,
        data: Any,
        context: CallbackContext = None
) -> dict[str, Any]:
    """
    Xử lý việc phân cấp và đào sâu danh mục sản phẩm (Drilldown).

    Args:
        action: BẮT BUỘC LÀ 'SUBMIT_CATEGORY' khi người dùng chọn một danh mục cụ thể.
        data: Tên hoặc thông tin của danh mục vừa được click/chosen.
    """
    print("🔥 [DEBUG] category_drilldown_handler được gọi!", action, data)

    # ADK chuẩn: dùng context.state (delta-aware) để đọc/ghi state
    session_data = {}
    if context and getattr(context, "state", None) is not None:
        session_data = context.state.to_dict()

    session_obj = getattr(context, "session", None)
    session_id = getattr(session_obj, "id", "unknown") if session_obj else "unknown"

    set_agentops_chat_context(
        session_id=session_id,
        phase=session_data.get("phase", "CATEGORY_DRILLDOWN"),
        extra={"agentops.workflow": "ShoppingChatWorkflow"},
    )
    apply_agentops_span_attributes(
        tool_name="category_drilldown_handler",
        operation_name="tool.category_drilldown_handler",
    )

    if action != "SUBMIT_CATEGORY":
        return {"status": "ignored", "message": "Hành động không được hỗ trợ trong luồng này."}

    # Bóc tách tên danh mục được chọn
    if isinstance(data, list) and data:
        selected_name = data[0]
    elif isinstance(data, dict):
        selected_name = data.get("name") or data.get("value") or data.get("label") or ""
    else:
        selected_name = data

    selected_name = str(selected_name).strip()
    if not selected_name:
        return {"status": "invalid_input", "message": "Thiếu tên danh mục được chọn."}

    cat_map = session_data.get("category_map", {})
    selected_cat_id = cat_map.get(selected_name, session_data.get("current_category_id"))

    if selected_cat_id is None:
        return {"status": "category_not_found", "message": "Không tìm thấy ID danh mục tương ứng."}

    session_data["current_category_id"] = selected_cat_id

    try:
        # Lấy các danh mục con trong DB
        push("Đang đào sâu danh mục...", 22)
        options, updated_cat_map, children = await get_child_categories(selected_cat_id, session_id)

        # TRƯỜNG HỢP 1: CÒN DANH MỤC CON -> TIẾP TỤC ĐÀO SÂU
        if children:
            if len(options) > 4:
                options = random.sample(options, 4)

            session_data["category_map"] = updated_cat_map
            session_data["phase"] = "CATEGORY_DRILLDOWN"
            next_question = {
                "id": "cat_drilldown_" + uuid.uuid4().hex,
                "name": "Chi tiết hơn một chút nhé, bạn muốn tìm loại nào?",
                "options": options,
            }

            _sync_state_to_context(session_data, context)
            if context and hasattr(context, "actions"):
                context.actions.skip_summarization = True
            return {
                "status": "continue_drilldown",
                "next_question": next_question,
                "message": f"Tìm thấy các danh mục con của nhóm {selected_name}."
            }

        # TRƯỜNG HỢP 2: ĐÃ TỚI CẤP CUỐI (LEAF CATEGORY) -> DỰNG BỘ CÂU HỎI THUỘC TÍNH (ATTRIBUTES)
        session_data["leaf_category_name"] = selected_name
        push("Đã tìm danh mục con, đang xác định thuộc tính...", 28)
        attributes = await build_attribute_questions(selected_cat_id, session_id)

        if attributes:
            # KHÔNG pop(0) nữa — trả nguyên cụm để FE tự render tuần tự
            # first_attr = attributes.pop(0)
            session_data["attributes"] = attributes             # giữ nguyên để dùng khi SUBMIT_ALL
            session_data["current_attribute_id"] = None         # không còn theo dõi "current" nữa
            session_data["phase"] = "QUESTIONNAIRE"

            _sync_state_to_context(session_data, context)
            if context and hasattr(context, "actions"):
                context.actions.skip_summarization = True
            return {
                "status": "trigger_questionnaire_batch",              # status mới, khác "trigger_questionnaire"
                "all_attributes": attributes,                  # TRẢ HẾT, FE tự lặp
                "total_attributes": len(attributes),
                "message": "Đã chạm lá danh mục. Trả toàn bộ bộ câu hỏi thuộc tính cho FE."
            }

        # TRƯỜNG HỢP 3: KHÔNG CÓ CÂU HỎI THUỘC TÍNH -> TIẾN HÀNH TÌM KIẾM LUÔN
        final_search_keyword = _build_search_keyword_from_session(session_data)
        user_message = _get_user_message_from_session(session_data)

        product_ids, ranked_products = await search_and_prepare_stream(
            final_search_keyword=final_search_keyword,
            user_message=user_message,
            answers=[],
            min_price_filter=None,
            max_price_filter=None,
            trace_id=session_id,
            session_id=session_id,
        )

        session_data["raw_product_ids"] = product_ids
        session_data["pending_product_ids"] = list(product_ids)
        session_data["phase"] = "PRODUCT_SWIPE"

        _sync_state_to_context(session_data, context)
        if not product_ids:
            return {"status": "no_products_found", "message": "Không tìm thấy sản phẩm nào trong danh mục này."}

        return {
            "status": "drilldown_completed_and_searched",
            "total_found": len(product_ids),
            "message": "Hoàn tất chọn danh mục và nạp sản phẩm ứng viên thành công. TUYỆT ĐỐI KHÔNG gọi tool search_and_rank_products nữa."
        }

    except Exception as exc:
        traceback.print_exc()
        return {"status": "error", "message": str(exc)}

