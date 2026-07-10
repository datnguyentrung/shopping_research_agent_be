import os

from google.cloud import translate_v2 as translate
from app.services.agent_ops.decorators import trace, agent, operation, tool
from opentelemetry import trace as otel_trace

from app.core.config import settings

os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = settings.GOOGLE_APPLICATION_CREDENTIALS

GOOGLE_TRANSLATE_PRICE_PER_MILLION_CHARS = 20.0
GOOGLE_TRANSLATE_PRICE_PER_CHAR = GOOGLE_TRANSLATE_PRICE_PER_MILLION_CHARS / 1_000_000
GOOGLE_TRANSLATE_FREE_CHARS_PER_MONTH = 500_000

def estimate_translate_gross_cost(chars_sent: int) -> float:
    return chars_sent * GOOGLE_TRANSLATE_PRICE_PER_CHAR

@tool(name="GoogleTranslateService", cost=0.0)
async def get_bilingual_and_correct(text: str) -> dict:
    """
    Hàm nhận input (có thể sai chính tả), trả về dict chứa bản chuẩn EN và VI.
    """
    # Khởi tạo client v2 (Phương án 3)
    client = translate.Client()

    chars_sent = 0
    api_calls = 0

    # Bước 1: Gọi API dịch thử sang tiếng Anh
    # Mục đích: Vừa lấy bản tiếng Anh, vừa để Google cho biết ngôn ngữ gốc là gì
    first_pass = client.translate(text, target_language='en')
    chars_sent += len(text)
    api_calls += 1

    detected_lang = first_pass['detectedSourceLanguage']

    if detected_lang == 'vi':
        # --- TRƯỜNG HỢP INPUT LÀ TIẾNG VIỆT (VD: "áo khócac") ---
        # 1. Bản tiếng Anh chuẩn đã có từ first_pass
        en_text = first_pass['translatedText']

        # 2. Dịch ngược tiếng Anh chuẩn về tiếng Việt để sửa lỗi chính tả
        vi_pass = client.translate(en_text, target_language='vi')
        chars_sent += len(en_text)
        api_calls += 1

        vi_text = vi_pass['translatedText']

    else:
        # --- TRƯỜNG HỢP INPUT LÀ TIẾNG ANH (VD: "shoee") ---
        # 1. Dịch text gốc sang tiếng Việt để lấy bản tiếng Việt chuẩn
        vi_pass = client.translate(text, target_language='vi')
        chars_sent += len(text)
        api_calls += 1

        vi_text = vi_pass['translatedText']

        # 2. Dịch ngược tiếng Việt chuẩn về tiếng Anh để sửa lỗi chính tả
        en_pass = client.translate(vi_text, target_language='en')
        chars_sent += len(vi_text)
        api_calls += 1

        en_text = en_pass['translatedText']

    gross_cost_usd = estimate_translate_gross_cost(chars_sent)

    # Ghi usage/cost lên AgentOps span hiện tại
    span = otel_trace.get_current_span()
    span.set_attribute("business.provider", "google_cloud")
    span.set_attribute("business.service", "cloud_translation_basic")
    span.set_attribute("business.tool.name", "GoogleTranslateService")

    span.set_attribute("business.usage.api_calls", api_calls)
    span.set_attribute("business.usage.chars_sent", chars_sent)
    span.set_attribute("business.usage.detected_source_language", detected_lang)

    span.set_attribute("business.cost.gross_usd", gross_cost_usd)
    span.set_attribute("business.cost.unit_price_usd_per_char", GOOGLE_TRANSLATE_PRICE_PER_CHAR)
    span.set_attribute(
        "business.cost.unit_price_usd_per_million_chars",
        GOOGLE_TRANSLATE_PRICE_PER_MILLION_CHARS,
    )

    span.set_attribute(
        "business.pricing.free_tier_chars_per_month",
        GOOGLE_TRANSLATE_FREE_CHARS_PER_MONTH,
    )
    span.set_attribute("business.pricing.free_tier_model", "monthly_credit")

    # Xử lý text để in thường (lowercase) cho giống format của bạn
    return {
        "en": en_text.lower(),
        "vi": vi_text.lower()
    }

# ==========================================
# TEST THỬ KẾT QUẢ
# ==========================================

# inputs = ["áo khócac", "shoee", "cơm gừ", "wateer"]
#
# for word in inputs:
#     result = get_bilingual_and_correct(word)
#     print(f"Nhập: {word} -> Output: en: {result['en']}, vi: {result['vi']}")

