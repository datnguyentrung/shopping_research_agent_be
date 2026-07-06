import os
import json
import pandas as pd
import asyncio
from google.genai import types

from app.services.agent_ops.token_usage_normalizer import (
    set_agentops_llm_usage_from_response,
)
from app.utils.request_model_service import get_client

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CATEGORY_CSV_PATH = os.path.join(BASE_DIR, "data", "category.csv")
OUTPUT_JSON_PATH = os.path.join(BASE_DIR, "data", "outfit_rules_generated.json")


async def generate_rules_from_gemini():
    print(f"📂 Đang đọc danh sách category từ: {CATEGORY_CSV_PATH}")

    df = pd.read_csv(CATEGORY_CSV_PATH)
    categories = df['name_vi'].dropna().unique().tolist()

    print(f"🔍 Đã lấy được {len(categories)} danh mục thời trang. Bắt đầu xử lý hàng loạt (Batching)...")

    system_instruction = """
    Bạn là một Fashion Stylist chuyên nghiệp và một Data Engineer. 
    Nhiệm vụ của bạn là xem xét danh sách các loại trang phục dưới đây, sau đó ghép chúng thành các CẶP PHỐI ĐỒ (Outfit Pairs) cực kỳ hợp lý theo nguyên tắc:
    1. Một cặp gồm 1 món mặc trên (Top: Áo) và 1 món mặc dưới (Bottom: Quần/Váy/Giày).
    2. Gắn nhãn Phong cách (Style) cho cặp đồ đó (Ví dụ: office_wear, streetwear, vintage, minimalist, athleisure, bohemian...).
    3. Bạn phải tạo ra sự đa dạng, mix-match thông minh và thực tế. Đừng tạo ra những cặp lố bịch.

    Tuyệt đối chỉ trả về dữ liệu định dạng JSON Array, không giải thích gì thêm.
    """

    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.3,  # Giảm nhiệt độ để logic chặt chẽ hơn
        response_mime_type="application/json",
        response_schema={
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "top": {"type": "STRING", "description": "Tên loại áo (trích xuất từ danh sách)"},
                    "bottom": {"type": "STRING", "description": "Tên loại quần/váy/giày (trích xuất từ danh sách)"},
                    "style": {"type": "STRING",
                              "description": "Tên phong cách (tiếng Anh: office_wear, streetwear...)"},
                    "reason": {"type": "STRING",
                               "description": "Giải thích ngắn gọn (1 câu) vì sao mix 2 món này lại hợp"}
                },
                "required": ["top", "bottom", "style", "reason"]
            }
        }
    )

    client = get_client()
    all_rules = []
    batch_size = 150  # Số lượng nhãn mỗi lần gửi

    for i in range(0, len(categories), batch_size):
        batch_cats = categories[i:i + batch_size]
        print(f"⏳ Đang gửi Lô {i // batch_size + 1} ({len(batch_cats)} nhãn)...")

        user_prompt = f"Danh sách các loại trang phục:\n{json.dumps(batch_cats, ensure_ascii=False)}\n\nHãy vét cạn danh sách trên để tạo ra TỐI ĐA các cặp phối đồ hợp lý nhất có thể."

        try:
            response = await client.aio.models.generate_content(
                model="gemini-3.1-flash-lite-preview",
                contents=user_prompt,
                config=config,
            )
            set_agentops_llm_usage_from_response(
                response,
                model="gemini-3.1-flash-lite-preview",
                provider="gemini",
            )

            batch_rules = json.loads(response.text)
            all_rules.extend(batch_rules)
            print(f"  -> Lô {i // batch_size + 1} thu được {len(batch_rules)} quy tắc.")

            # Ngủ 2 giây để tránh bị Google API Rate Limit
            await asyncio.sleep(2)

        except Exception as e:
            print(f"❌ Lỗi ở Lô {i // batch_size + 1}: {e}")
            continue

    # Lọc trùng lặp (nếu có các cặp top-bottom bị trùng giữa các lô)
    unique_rules = {f"{r['top']}-{r['bottom']}": r for r in all_rules}.values()

    with open(OUTPUT_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(list(unique_rules), f, ensure_ascii=False, indent=4)

    print(f"\n✅ HOÀN TẤT TOÀN BỘ! Đã càn quét xong {len(categories)} nhãn.")
    print(f"🔥 Thu được tổng cộng {len(unique_rules)} quy tắc phối đồ độc nhất.")
    print(f"💾 File đã được ghi đè tại: {OUTPUT_JSON_PATH}")


if __name__ == "__main__":
    asyncio.run(generate_rules_from_gemini())
