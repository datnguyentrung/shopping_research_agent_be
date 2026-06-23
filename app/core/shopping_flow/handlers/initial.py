from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import FunctionTool
from app.tools.gg_translate_tool import get_bilingual_and_correct
from app.tools.query_category_classifier_tool import classify_keyword_topk
from app.core.shopping_flow.phase_utils import get_child_categories, search_and_prepare_stream
from app.core.shopping_flow.progress_queue import push


# ==========================================
# TOOL 1: Dành cho việc phân loại & tra cứu danh mục
# ==========================================
@FunctionTool
async def analyze_and_categorize_request(user_message: str, context: CallbackContext = None):
    """
    Công cụ để dịch từ khóa, phân loại danh mục sản phẩm và tra cứu danh mục con.
    """
    push("Đang dịch từ khóa...", 3)
    translation = await get_bilingual_and_correct(user_message)
    vi_keyword, en_keyword = translation.get("vi"), translation.get("en")

    push("Đang phân loại danh mục sản phẩm...", 8)
    categories = classify_keyword_topk(en_keyword, k=1)
    top_cat = categories[0] if categories else None

    if not top_cat or top_cat.get('score', 0) < 0.5:
        return {"status": "unclear", "vi_keyword": vi_keyword, "message": "Cần mở danh mục Thời trang chung"}

    push("Đã xác định danh mục, đang tra cứu chi tiết...", 14)
    options, cat_mapping, _ = await get_child_categories(top_cat["category_id"], trace_id="adk_trace")

    if context and getattr(context, "state", None) is not None:
        context.state["category_map"] = cat_mapping
        context.state["current_category_id"] = top_cat["category_id"]

        context.state["vi_keyword"] = vi_keyword
        context.state["original_keyword"] = user_message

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
async def search_and_rank_products(keyword: str, user_message: str, context: CallbackContext = None):
    """
    Công cụ tìm kiếm sản phẩm trên e-commerce và dùng AI chấm điểm xếp hạng.
    Gọi công cụ này sau khi đã xác định rõ từ khóa và danh mục.
    """
    # Tái sử dụng hàm search_and_prepare_stream siêu việt của bạn
    raw_products, ranked_stream = await search_and_prepare_stream(
        final_search_keyword=keyword,
        user_message=user_message,
        answers=[],
        trace_id="adk_search"
    )

    # ADK DatabaseSessionService không serialize được async_generator
    # → Consume hết stream và trả về list
    products = []
    async for product in ranked_stream:
        p_dict = product.model_dump(by_alias=True) if hasattr(product, "model_dump") else product
        products.append(p_dict)

    if context and getattr(context, "state", None) is not None:
        context.state["pending_products"] = products

    return {
        "status": "success",
        "total_found": len(products),
        "products": products
    }