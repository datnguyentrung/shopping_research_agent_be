from google.adk.tools import FunctionTool
from app.tools.gg_translate_tool import get_bilingual_and_correct
from app.tools.query_category_classifier_tool import classify_keyword_topk
from app.core.shopping_flow.phase_utils import get_child_categories, search_and_prepare_stream


# ==========================================
# TOOL 1: Dành cho việc phân loại & tra cứu danh mục
# ==========================================
@FunctionTool
async def analyze_and_categorize_request(user_message: str):
    """
    Công cụ để dịch từ khóa, phân loại danh mục sản phẩm và tra cứu danh mục con.
    """
    translation = await get_bilingual_and_correct(user_message)
    vi_keyword, en_keyword = translation.get("vi"), translation.get("en")

    categories = classify_keyword_topk(en_keyword, k=1)
    top_cat = categories[0] if categories else None

    if not top_cat or top_cat.get('score', 0) < 0.5:
        return {"status": "unclear", "vi_keyword": vi_keyword, "message": "Cần mở danh mục Thời trang chung"}

    options, _, _ = get_child_categories(top_cat["category_id"], trace_id="adk_trace")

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
async def search_and_rank_products(keyword: str, user_message: str):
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

    # ADK cho phép Tool trả về một Async Iterator (stream) cực kỳ mượt
    async def product_generator():
        async for product in ranked_stream:
            # Chỉ trả về data thuần, ADK Runner sẽ tự bắt stream này và báo cho UI
            yield product.model_dump(by_alias=True)

    return product_generator()