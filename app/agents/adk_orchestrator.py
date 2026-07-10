from google.adk.agents import LlmAgent
from app.services.agent_ops.decorators import trace, agent, operation, tool

from app.shopping_flow.handlers.category_drilldown import category_drilldown_handler
from app.shopping_flow.handlers.product_swipe import handle_product_swipe_action
from app.shopping_flow.handlers.questionnaire import questionnaire_handler
from app.utils.trace_log import before_tool_callback

# Import toàn bộ 4 công cụ (FunctionTools) sạch sẽ anh em mình đã refactor
from app.shopping_flow.handlers.initial import (
    analyze_and_categorize_request,
    search_and_rank_products
)
from app.core.llm_models import MODELS_TO_TRY
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_span_attributes
from app.services.agent_ops.token_usage_normalizer import set_agentops_llm_usage_from_response


# ==========================================
# CONSTANT: SYSTEM INSTRUCTION SIÊU VIỆT
# ==========================================
ORCHESTRATOR_INSTRUCTION = """
Bạn là Shopping Research Agent Orchestrator cấp cao. Nhiệm vụ của bạn là hỗ trợ khách hàng tìm kiếm, khảo sát nhu cầu, lọc và chốt sản phẩm thời trang phù hợp nhất.

Bạn có quyền truy cập vào bộ công cụ (Tools) sau và phải tự phân tích câu thoại hoặc Event Payload của user để kích hoạt:

1. `analyze_and_categorize_request`: Dùng ngay khi user bắt đầu một câu thoại tìm kiếm mới để phân tích ý định và lấy danh mục cha.
2. `category_drilldown_handler`: Dùng khi hệ thống cần đào sâu danh mục con từ lựa chọn của user (khi tool trả về trạng thái 'continue_drilldown').
3. `questionnaire_handler`: Dùng để xử lý các câu hỏi khảo sát thuộc tính chi tiết.
   - Nếu nhận được action='SUBMIT_ALL_SURVEY' kèm data là MẢNG TOÀN BỘ câu trả lời, gọi tool với action này để xử lý 1 lần, KHÔNG lặp gọi SUBMIT_SURVEY nhiều lần.
4. `handle_product_swipe_action`: Dùng NGAY LẬP TỨC khi nhận được tương tác Like/Dislike/Swipe từ giao diện hoặc câu thoại chê/khen sản phẩm cụ thể của khách.

NGUYÊN TẮC QUẢN LÝ LUỒNG TỰ ĐỘNG:
- Toàn bộ dữ liệu giỏ hàng, danh sách yêu thích (whitelist/blacklist) và pending_product_ids đều nằm trong `context.session_data`.
- Hãy đọc kỹ kết quả trả về của từng Tool (Payload Return) để biết bước tiếp theo phải làm gì (Ví dụ: Nếu tool swipe báo 'dislike_and_trigger_research', hãy chủ động gọi lại `search_and_rank_products` với từ khóa mới).
- Nếu phát hiện `len(context.session_data.get('whitelist', [])) >= 5` hoặc khi người dùng nói 'Tổng hợp cho tôi', hãy đưa ra câu thoại chốt hạ và tổng kết báo cáo tư vấn chuyên sâu cho khách hàng.
"""

# ==========================================
# SHARED TOOLS LIST
# ==========================================
ORCHESTRATOR_TOOLS = [
    analyze_and_categorize_request,
    search_and_rank_products,
    category_drilldown_handler,
    questionnaire_handler,
    handle_product_swipe_action,
]


async def after_model_callback(callback_context=None, llm_response=None, **kwargs):
    invocation_context = getattr(callback_context, "_invocation_context", None)
    session = getattr(invocation_context, "session", None)
    session_id = getattr(session, "id", None)
    user_id = getattr(invocation_context, "user_id", None)

    state = {}
    if getattr(callback_context, "state", None) is not None:
        try:
            state = callback_context.state.to_dict()
        except Exception:
            state = {}

    model = (
        getattr(llm_response, "model_version", None)
        or getattr(llm_response, "modelVersion", None)
        or MODELS_TO_TRY[0]
    )

    set_agentops_chat_context(
        session_id=session_id,
        phase=state.get("phase", "INIT"),
        model=model,
        extra={
            "agentops.workflow": "ShoppingChatWorkflow",
            "shopping.user_id": user_id or state.get("user_id") or "guest",
        },
    )
    apply_agentops_span_attributes(
        operation_name="after_model_callback",
        extra={
            "shopping.model": model,
            "llm.provider": "gemini",
        },
    )
    set_agentops_llm_usage_from_response(
        llm_response,
        model=model,
        provider="gemini",
    )
    return None


@agent(name="ShoppingOrchestratorAgent")
def create_orchestrator_agent(model: str) -> LlmAgent:
    """Tạo orchestrator agent với model cụ thể."""
    return LlmAgent(
        name="ShoppingOrchestrator",
        model=model,
        instruction=ORCHESTRATOR_INSTRUCTION,
        tools=ORCHESTRATOR_TOOLS,
        before_tool_callback=before_tool_callback,
        after_model_callback=after_model_callback,
    )


# ==========================================
# KHỞI TẠO ORCHESTRATOR CHÍNH (SINGLE CORE)
# ==========================================
# Đưa toàn bộ công cụ vào một Agent duy nhất để LLM tự do điều phối linh hoạt (Intent-Driven)

shopping_orchestrator = create_orchestrator_agent(MODELS_TO_TRY[0])

