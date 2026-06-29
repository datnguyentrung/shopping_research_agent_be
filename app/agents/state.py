from typing import TypedDict, Optional, Any, Dict, List
from uuid import UUID


class ShoppingState(TypedDict, total=False):
    session_id: str
    user_id: Optional[UUID]  # UUID của user đã đăng nhập (Supabase Auth), None nếu guest
    phase: str # INIT, CATEGORY_DRILLDOWN, QUESTIONNAIRE, PRODUCT_SWIPE, FINAL_SUMMARY

    # User Input
    original_keyword: str
    vi_keyword: str
    current_message: str
    hidden_action: Optional[str]
    hidden_payload: Any

    # Flow Data
    category_map: Dict[str, str]
    current_category_id: str
    leaf_category_name: str
    attributes: List[Dict[str, Any]]
    current_attribute_id: int
    answers: List[Dict[str, Any]]
    chat_history: List[Dict[str, Any]]

    # Products & Feedback — chỉ lưu ID, chi tiết cache trên Redis
    raw_product_ids: List[str]
    pending_product_ids: List[str]
    whitelist: List[str]       # list of product_id (liked)
    blacklist: List[str]       # list of product_id (disliked)
    preferred_keywords: List[str]