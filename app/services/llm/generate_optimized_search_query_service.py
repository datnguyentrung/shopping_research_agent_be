import os
from typing import Optional, List

from litellm.types.interactions.generated import ThinkingLevel
from google.genai.types import Part, ThinkingLevel, GenerateContentConfig, Content, ThinkingConfig, Schema, Type
from google import genai

from app.utils.fallback_service import generate_with_fallback_async, _safe_json_loads


async def extract_structured_data(
        think_level: ThinkingLevel,
        prompts: str,
        properties: dict,
        images_bytes: Optional[List[bytes]] = None) -> dict:
    """
    Trích xuất thuộc tính quần áo bằng JSON Schema kết hợp cơ chế Fallback (Hỗ trợ nhiều ảnh).
    """
    parts = [Part.from_text(text=prompts)]

    if images_bytes:
        for img in images_bytes:
            parts.append(Part.from_bytes(data=img, mime_type="image/jpeg"))

    contents = [Content(role="user", parts=parts)]

    config = GenerateContentConfig(
        thinking_config=ThinkingConfig(thinking_level=think_level),
        response_mime_type="application/json",
        response_schema=genai.types.Schema(
            type=genai.types.Type.OBJECT,
            properties=properties,
        ),
    )

    try:
        json_string = await generate_with_fallback_async(contents=contents, config=config)
        return _safe_json_loads(json_string, default_val={})
    except Exception as e:
        print(f"[Error] generate_garment_properties thất bại: {e}")
        return {}


async def analyze_and_formulate_query(
        person_image_path: str,
        garment_image_path: Optional[str],
        product_name: Optional[str],
        top_styles: List[str],
        graph_knowledge: List[dict] = None  # Nhận bộ quy tắc từ Neo4j
) -> dict:
    """
    All-in-One Vision Agent tích hợp GraphRAG:
    1. Đọc ảnh người -> Lấy vóc dáng, màu da.
    2. Nhận Knowledge Graph -> Lấy quy luật phối đồ.
    3. Trả về từ khóa đã được Neo4j "bảo kê" để ném cho Vertex AI.
    """
    images = []
    try:
        with open(person_image_path, "rb") as f:
            images.append(f.read())

        if garment_image_path and os.path.isfile(garment_image_path):
            with open(garment_image_path, "rb") as f:
                images.append(f.read())
    except Exception as e:
        print(f"[Error] Lỗi đọc file ảnh: {e}")
        return {}

    prod_context = product_name or "Unknown Product"
    style_context = ", ".join(top_styles) if top_styles else "Tự do"

    # Chuyển đổi Graph Node thành Text Context cho LLM
    graph_text = ""
    if graph_knowledge:
        graph_text = "GỢI Ý TỪ KNOWLEDGE GRAPH (QUY LUẬT PHỐI ĐỒ NGÀNH HÀNG):\n"
        for p in graph_knowledge:
            graph_text += f"- Phong cách {p.get('Style', 'Phối đồ')}: Áo '{p.get('Top') or p.get('Target', '')}' phối với Quần/Váy '{p.get('Bottom') or p.get('Companion', '')}'. LÝ DO: {p.get('Reason', '')}\n"

    system_prompt = f"""Bạn là Chuyên gia Stylist & Kỹ sư Dữ liệu E-commerce. 
        Image 1 là ảnh người dùng. Image 2 (nếu có) là sản phẩm KHÁCH HÀNG ĐÃ CÓ SẴN: '{prod_context}'.
        Phong cách yêu thích của họ: {style_context}.

        {graph_text}

        Nhiệm vụ:
        1. Phân tích vóc dáng và màu da người dùng từ Image 1.
        2. Nhận diện danh mục (Upper-body, Lower-body, Dress) của sản phẩm ở Image 2 (nếu có).
        3. Tạo mô tả VTON (vật lý, cấu trúc) cực kỳ chi tiết cho sản phẩm ở Image 2.
        4. Sáng tạo từ khóa tìm kiếm (search query) Shopee/Tiki NGẮN GỌN để tìm TRANG PHỤC PHỐI CÙNG (phần còn thiếu của set đồ). TUYỆT ĐỐI BÁM SÁT Gợi ý từ Knowledge Graph.
        """

    properties = {
        "person_body_type": Schema(type=Type.STRING, description="slim/athletic/curvy/plus-size/petite"),
        "person_skin_tone": Schema(type=Type.STRING, description="fair/light/medium/tan/dark"),
        "garment_category": Schema(type=Type.STRING, description="Upper-body, Lower-body, Dress, or Unknown"),
        "vton_description": Schema(type=Type.STRING, description="Mô tả cấu trúc vật lý của sản phẩm..."),

        # Bắt LLM phải dựa vào Graph để ra từ khóa
        "search_query_upper": Schema(type=Type.STRING,
                                     description="Từ khóa E-commerce tìm ÁO. Lấy chính xác loại áo từ Graph (VD: 'Áo sơ mi lụa nữ phong cách tối giản công sở')."),
        "search_query_lower": Schema(type=Type.STRING,
                                     description="Từ khóa E-commerce tìm QUẦN/VÁY. Lấy chính xác loại quần từ Graph (VD: 'Quần âu ống suông nữ phong cách tối giản công sở')."),

        # Lấy lý do để truyền về cho LLM Reranker nói chuyện với khách
        "graph_reasoning": Schema(
            type=Type.STRING,
            description="Giải thích logic phối đồ: Dựa vào Knowledge Graph, giải thích tại sao loại trang phục tìm kiếm thêm lại phối hợp hoàn hảo với sản phẩm khách có sẵn (Image 2) và tôn lên vóc dáng của họ. KHÔNG được chỉ miêu tả/khen sản phẩm ở Image 2."
        )
    }

    return await extract_structured_data(
        think_level=ThinkingLevel.LOW,
        prompts=system_prompt,
        properties=properties,
        images_bytes=images
    )