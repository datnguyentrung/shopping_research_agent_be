"""
Tất cả công cụ (Tools) mà Shopping Agent sử dụng cho Tool Calling.
"""

from google.genai import types
from app.ml_services.google_translate import get_bilingual_and_correct
from app.ml_services.query_category_classifier import classify_keyword_topk

AVAILABLE_TOOLS = {
    "get_bilingual_and_correct": get_bilingual_and_correct,
    "classify_keyword_topk": classify_keyword_topk,
}
