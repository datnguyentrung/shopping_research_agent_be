from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from app.schemas.product_schemas import CapturedData


class Time(BaseModel):
    model_config = ConfigDict(populate_by_name=True, alias_generator=to_camel, from_attributes=True)
    create_time: datetime | None = None
    update_time: datetime | None = None


class Answer(BaseModel):
    """Một câu trả lời trong questionnaire (vd: {'attribute_id': 1244, 'selected_options': ['Nam']})."""
    attribute_id: int
    selected_options: list[str]


class BlackListItem(BaseModel):
    """Một sản phẩm user dislike (đã chuẩn snake_case)."""
    reason: str
    decision: str
    product_id: str


class WhiteListItem(BaseModel):
    """Một sản phẩm user like (đã chuẩn snake_case)."""
    decision: str
    product_id: str


class Attribute(BaseModel):
    """Một câu hỏi questionnaire attribute."""
    id: int
    name: str
    options: list[str]


class ChatMessage(BaseModel):
    """Một tin nhắn trong chat_history."""
    role: str
    content: str


class SessionState(BaseModel):
    # ── Core ──
    session_id: str
    user_id: str
    phase: str  # INIT, CATEGORY_DRILLDOWN, QUESTIONNAIRE, PRODUCT_SWIPE, FINAL_SUMMARY, DONE, ERROR

    # ── User Input ──
    vi_keyword: str = ""
    original_keyword: str = ""
    current_message: str = ""
    hidden_action: str = ""
    hidden_payload: dict[str, Any] = Field(default_factory=dict)

    # ── Questionnaire ──
    category_map: dict[str, str] = Field(default_factory=dict)
    current_category_id: str = ""
    leaf_category_name: str = ""
    attributes: list[Attribute] = Field(default_factory=list)
    current_attribute_id: int | None = None
    answers: list[Answer] = Field(default_factory=list)

    # ── Products & Feedback ──
    raw_products: list[CapturedData] = Field(default_factory=list)
    pending_products: list[CapturedData] = Field(default_factory=list)
    whitelist: list[WhiteListItem] = Field(default_factory=list)
    blacklist: list[BlackListItem] = Field(default_factory=list)
    preferred_keywords: list[str] = Field(default_factory=list)

    # ── History ──
    chat_history: list[ChatMessage] = Field(default_factory=list)


class SessionResponse(Time):
    # from_attributes=True là BẮT BUỘC để Pydantic tự động map từ SQLAlchemy model
    model_config = ConfigDict(populate_by_name=True, alias_generator=to_camel, from_attributes=True)

    id: str
    title: Optional[str] = None
    user_id: Optional[str] = None