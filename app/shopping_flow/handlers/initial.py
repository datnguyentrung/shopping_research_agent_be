from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import FunctionTool
from app.services.agent_ops.decorators import trace, agent, operation, tool
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_span_attributes
from app.ml_services.google_translate import get_bilingual_and_correct
from app.ml_services.query_category_classifier import classify_keyword_topk
from app.shopping_flow.phase_utils import get_child_categories, search_and_prepare_stream
from app.shopping_flow.progress_queue import push
import logging
# Khởi tạo logger
logger = logging.getLogger(__name__)

# ==========================================
# TOOL 1: Dành cho việc phân loại & tra cứu danh mục
# ==========================================
@FunctionTool
@operation(name="AnalyzeAndCategorizeRequest")
async def analyze_and_categorize_request(user_message: str, context: CallbackContext = None):
    """
    Công cụ để dịch từ khóa, phân loại danh mục sản phẩm và tra cứu danh mục con.
    """
    session_id = getattr(context.session, "id", None) if context and hasattr(context, "session") else None
    phase = getattr(context.state, "to_dict", lambda: {})().get("phase", "INIT") if context and hasattr(context, "state") else "INIT"
    set_agentops_chat_context(
        session_id=session_id,
        phase=phase,
        extra={"agentops.workflow": "ShoppingChatWorkflow"},
    )
    apply_agentops_span_attributes(
        tool_name="analyze_and_categorize_request",
        operation_name="tool.analyze_and_categorize_request",
    )
    push("Đang dịch từ khóa...", 3)
    translation = await get_bilingual_and_correct(user_message)
    vi_keyword, en_keyword = translation.get("vi"), translation.get("en")

    logger.info(f"Đã dịch xong từ khóa: {vi_keyword} - {en_keyword}")

    push("Đang phân loại danh mục sản phẩm...", 8)
    categories = await classify_keyword_topk(en_keyword, k=1)
    top_cat = categories[0] if categories else None

    if not top_cat or top_cat.get('score', 0) < 0.5:
        return {"status": "unclear", "vi_keyword": vi_keyword, "message": "Cần mở danh mục Thời trang chung"}

    push("Đã xác định danh mục, đang tra cứu chi tiết...", 14)
    options, cat_mapping, children = await get_child_categories(top_cat["category_id"], trace_id="adk_trace")

    if context and getattr(context, "state", None) is not None:
        context.state["category_map"] = cat_mapping
        context.state["current_category_id"] = top_cat["category_id"]
        context.state["phase"] = "CATEGORY_DRILLDOWN"

        context.state["vi_keyword"] = vi_keyword
        context.state["original_keyword"] = user_message

    # Chặn LLM gọi thừa: không cần Gemini tóm tắt JSON này
    if context and hasattr(context, "actions"):
        context.actions.skip_summarization = True

    if not children:
        # Lấy luôn câu hỏi thuộc tính giống hệt bên drilldown
        from app.shopping_flow.phase_utils import build_attribute_questions
        session_id = getattr(context.session, "id", "unknown") if context and hasattr(context, "session") else "unknown"

        attributes = await build_attribute_questions(top_cat["category_id"], session_id)

        if attributes:
            if context and getattr(context, "state", None) is not None:
                context.state["attributes"] = attributes
                context.state["current_attribute_id"] = None
                context.state["phase"] = "QUESTIONNAIRE"

            return {
                "status": "trigger_questionnaire_batch",  # FE sẽ nhận diện và vẽ câu hỏi
                "all_attributes": attributes,
                "total_attributes": len(attributes),
                "category_id": top_cat["category_id"],
                "message": "Từ khóa đã chi tiết đến danh mục lá. Trả bộ câu hỏi thuộc tính."
            }

    return {
        "status": "success",
        "category_id": top_cat["category_id"],
        "category_name": top_cat["category_name"],
        "vi_keyword": vi_keyword,
        "child_options": options
    }


# ==========================================
# TOOL 2: Dành cho việc Search & LLM Rerank
# ==========================================
@FunctionTool
@operation(name="SearchAndRankProducts")
async def search_and_rank_products(keyword: str, user_message: str, context: CallbackContext = None):
    """
    Công cụ tìm kiếm sản phẩm trên e-commerce và dùng AI chấm điểm xếp hạng.
    Gọi công cụ này sau khi đã xác định rõ từ khóa và danh mục.
    """
    session_id = None
    if context and getattr(context, "session", None) is not None:
        session_id = getattr(context.session, "id", None)

    phase = getattr(context.state, "to_dict", lambda: {})().get("phase", "INIT") if context and hasattr(context, "state") else "INIT"
    set_agentops_chat_context(
        session_id=session_id,
        phase=phase,
        extra={"agentops.workflow": "ShoppingChatWorkflow"},
    )
    apply_agentops_span_attributes(
        tool_name="search_and_rank_products",
        operation_name="tool.search_and_rank_products",
    )

    # Tái sử dụng hàm search_and_prepare_stream
    product_ids, products = await search_and_prepare_stream(
        final_search_keyword=keyword,
        user_message=user_message,
        answers=[],
        trace_id="adk_search",
        session_id=session_id,
    )

    if context and getattr(context, "state", None) is not None:
        context.state["raw_product_ids"] = product_ids
        context.state["pending_product_ids"] = list(product_ids)
        context.state["phase"] = "PRODUCT_SWIPE"

    # Chặn LLM gọi thừa: không cần Gemini tóm tắt kết quả search
    if context and hasattr(context, "actions"):
        context.actions.skip_summarization = True

    return {
        "status": "success",
        "total_found": len(products),
        "products": products
    }

