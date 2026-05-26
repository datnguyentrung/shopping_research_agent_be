from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, func, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from app.core.database import Base


class UserStyle(Base):
    __tablename__ = 'user_styles'

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)

    # style_id lưu key từ JSON: minimalist, vintage, office_wear...
    style_id = Column(String(50), nullable=False)

    # Điểm tích lũy thể hiện mức độ yêu thích
    score = Column(Float, nullable=False, default=0.0)

    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint('user_id', 'style_id', name='uq_user_style'),
    )