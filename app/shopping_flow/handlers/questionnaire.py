import asyncio
import logging
import traceback
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import FunctionTool
from app.services.agent_ops.decorators import trace, agent, operation, tool

from app.shopping_flow.phase_utils import search_and_prepare_stream, build_search_keyword_from_answers
from app.shopping_flow.progress_queue import push
from app.agents.state import ShoppingState
from app.core.database import AsyncSessionLocal
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_span_attributes
from app.services.graph.graph_tracking_service import GraphTrackingService
from app.services.style_scoring_service import StyleScoringService

logger = logging.getLogger(__name__)


def _sync_state(session_data: dict, context: CallbackContext):
    """Đẩy thay đổi từ local dict vào context.state (delta-aware)."""
    if context and getattr(context, "state", None) is not None:
        context.state.update(session_data)


def _get_user_message_from_state(state: ShoppingState) -> str:
    """
    Lấy user_message có ngữ cảnh đầy đủ hoàn toàn từ State.
    """
    current_message = state.get("current_message", "").strip()
    if current_message:
        return current_message
    return (state.get("original_keyword") or "").strip()


@FunctionTool
@operation(name="HandleQuestionnaireAnswers")
async def questionnaire_handler(
        action: str,
        data: Any,
        context: CallbackContext = None,
) -> dict[str, Any]:
    """
    Xử lý phản hồi từ bảng hỏi khảo sát.
    - 'SUBMIT_SURVEY' / 'SKIP_SURVEY': flow cũ (1 câu / 1 lượt) — vẫn giữ để tương thích.
    - 'SUBMIT_ALL_SURVEY': flow mới — nhận TOÀN BỘ answers đã thu thập ở FE trong 1 lần.

    Args:
        action: 'SUBMIT_SURVEY' | 'SKIP_SURVEY' | 'SUBMIT_ALL_SURVEY'
        data: với SUBMIT_ALL_SURVEY, data là list[{"attribute_id": int, "selected_options": list}]
    """

    # ADK chuẩn: dùng context.state (delta-aware) để đọc/ghi state
    session_data = {}
    if context and getattr(context, "state", None) is not None:
        session_data = context.state.to_dict()
    session_obj = getattr(context, "session", None)
    session_id = getattr(session_obj, "id", "unknown") if session_obj else "unknown"

    set_agentops_chat_context(
        session_id=session_id,
        phase=session_data.get("phase", "QUESTIONNAIRE"),
        extra={"agentops.workflow": "ShoppingChatWorkflow"},
    )
    apply_agentops_span_attributes(
        tool_name="questionnaire_handler",
        operation_name="tool.questionnaire_handler",
    )

    # Chặn LLM gọi thừa: kết quả questionnaire là data cứng cho UI
    if context and hasattr(context, "actions"):
        context.actions.skip_summarization = True

    # Đảm bảo khởi tạo các cấu trúc dữ liệu cơ bản trong session
    if "answers" not in session_data: session_data["answers"] = []
    if "pending_product_ids" not in session_data: session_data["pending_product_ids"] = []

    user_id = session_data.get("user_id")

    try:
        # ==========================================
        # NHÁNH MỚI: NHẬN TOÀN BỘ ANSWERS 1 LẦN
        # ==========================================
        if action == "SUBMIT_ALL_SURVEY":
            if not isinstance(data, list):
                return {"status": "invalid_input", "message": "data phải là list các câu trả lời."}

            session_data["answers"] = data  # ghi đè toàn bộ, không append từng cái

            push("Đang xử lý câu trả lời khảo sát...", 38)

            # Chạy ngầm scoring 1 LẦN cho TẤT CẢ options (gộp lại tránh N task riêng)
            if user_id:
                all_options = []
                for ans in data:
                    all_options.extend(ans.get("selected_options", []))
                if all_options:
                    async def _run_scoring_async():
                        async with AsyncSessionLocal() as db:
                            await StyleScoringService.update_user_style_score(
                                db=db, user_id=user_id,
                                selected_options=all_options,
                                weight=3.0
                            )
                        GraphTrackingService.log_questionnaire_action(user_id, all_options)

                    asyncio.create_task(_run_scoring_async())

            # Bỏ qua bước "còn attribute nào không" — đi thẳng vào search
            push("Đang xây dựng từ khóa tìm kiếm...", 42)
            final_search_keyword, min_price_filter, max_price_filter = build_search_keyword_from_answers(session_data)
            user_message = _get_user_message_from_state(session_data)

            product_ids, ranked_products = await search_and_prepare_stream(
                final_search_keyword=final_search_keyword,
                user_message=user_message,
                answers=session_data["answers"],
                min_price_filter=min_price_filter,
                max_price_filter=max_price_filter,
                trace_id=session_id,
                session_id=session_id,
            )

            session_data["raw_product_ids"] = product_ids
            session_data["pending_product_ids"] = list(product_ids)
            session_data["phase"] = "PRODUCT_SWIPE"

            if context: _sync_state(session_data, context)
            if not product_ids:
                return {"status": "no_products_found", "message": "Không tìm thấy sản phẩm phù hợp."}

            return {
                "status": "survey_completed_and_searched",
                "total_found": len(product_ids),
                "search_keyword": final_search_keyword,
                "message": "Đã nhận toàn bộ câu trả lời. Hệ thống đã NGẦM TÌM KIẾM và re-rank xong. TUYỆT ĐỐI KHÔNG gọi tool search_and_rank_products nữa, hãy trả lời thẳng cho khách hàng."
            }

        # ==========================================
        # NHÁNH CŨ: SUBMIT_SURVEY / SKIP_SURVEY (giữ nguyên để tương thích ngược)
        # ==========================================
        if action == "SUBMIT_SURVEY":
            current_attr_id = session_data.get("current_attribute_id")
            session_data["answers"].append({
                "attribute_id": current_attr_id,
                "selected_options": data,
            })

            # Chạy ngầm việc tính điểm phong cách (weight=3.0 cho khảo sát)
            if user_id:
                logger.info(f"User {user_id} submitted survey for attribute {current_attr_id}. Starting background scoring.")
                async def _run_scoring_async():
                    async with AsyncSessionLocal() as db:
                        await StyleScoringService.update_user_style_score(
                            db=db, user_id=user_id,
                            selected_options=data,
                            weight=3.0
                        )
                    GraphTrackingService.log_questionnaire_action(user_id, data)
                asyncio.create_task(_run_scoring_async())

        # 2. KIỂM TRA XEM CÒN CÂU HỎI THUỘC TÍNH NÀO KHÔNG
        attributes = session_data.get("attributes", [])
        if attributes:
            next_attr = attributes.pop(0)
            session_data["current_attribute_id"] = next_attr["id"]
            session_data["attributes"] = attributes

            if context: _sync_state(session_data, context)
            return {
                "status": "continue_survey",
                "next_attribute": next_attr,
                "message": "Chuyển sang tiêu chí khảo sát tiếp theo."
            }

        # 3. KHI ĐÃ HẾT CÂU HỎI -> KÍCH HOẠT LUỒNG TÌM KIẾM VÀ CHẤM ĐIỂM SẢN PHẨM
        # Sử dụng lại các hàm helper cũ nhưng map trực tiếp từ session_data
        final_search_keyword, min_price_filter, max_price_filter = build_search_keyword_from_answers(session_data)
        user_message = _get_user_message_from_state(session_data)

        product_ids, ranked_products = await search_and_prepare_stream(
            final_search_keyword=final_search_keyword,
            user_message=user_message,
            answers=session_data["answers"],
            min_price_filter=min_price_filter,
            max_price_filter=max_price_filter,
            trace_id=session_id,
            session_id=session_id,
        )

        session_data["raw_product_ids"] = product_ids
        session_data["pending_product_ids"] = list(product_ids)
        session_data["phase"] = "PRODUCT_SWIPE"

        if context: _sync_state(session_data, context)
        if not product_ids:
            return {
                "status": "no_products_found",
                "message": "Không tìm thấy sản phẩm nào phù hợp với bộ tiêu chí đã chọn."
            }

        # Trả kết quả sạch về cho bộ não Orchestrator điều phối hiển thị mẫu đầu tiên
        return {
            "status": "survey_completed_and_searched",
            "total_found": len(product_ids),
            "search_keyword": final_search_keyword,
            "message": "Hoàn tất khảo sát. Hệ thống đã NGẦM TÌM KIẾM và re-rank xong. TUYỆT ĐỐI KHÔNG gọi tool search_and_rank_products nữa, hãy trả lời thẳng cho khách hàng."
        }

    except Exception as exc:
        traceback.print_exc()
        return {"status": "error", "message": str(exc)}

