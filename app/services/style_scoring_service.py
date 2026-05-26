from typing import List
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert

from app.entities.user_style import UserStyle

# Mapping các từ khóa thường gặp trong Attribute sang điểm Style
# Bạn có thể mở rộng mapping này dựa trên options thực tế trong DB của bạn
STYLE_KEYWORD_MAPPING = {
    "minimalist": ["đen", "trắng", "xám", "trơn", "tối giản", "cơ bản", "basic"],
    "vintage": ["nâu", "be", "cổ điển", "retro", "nhung", "denim", "họa tiết hoa"],
    "office_wear": ["sơ mi", "blazer", "quần âu", "lịch sự", "công sở", "nhã nhặn"],
    "streetwear": ["oversize", "form rộng", "hoodie", "jean rách", "cá tính"],
    "bohemian": ["thổ cẩm", "lanh", "rộng rãi", "tua rua", "màu sắc sặc sỡ"],
    "athleisure": ["thun", "co giãn", "thể thao", "jogger", "thoải mái"],
    "dark_academia": ["len", "kẻ sọc", "nâu sẫm", "áo gile", "thư sinh"],
    "cyberpunk": ["neon", "phản quang", "da bóng", "kim loại", "tương lai"]
}


class StyleScoringService:
    @staticmethod
    def update_user_style_score(db: Session, user_id: UUID, selected_options: List[str]):
        """
        Cập nhật điểm style_core cho user dựa trên các options họ chọn.
        """
        if not user_id or not selected_options:
            return

        # 1. Tính toán điểm cộng dồn cho mỗi style dựa trên lựa chọn
        score_updates = {style: 0.0 for style in STYLE_KEYWORD_MAPPING.keys()}

        for option in selected_options:
            option_lower = str(option).lower()
            for style_id, keywords in STYLE_KEYWORD_MAPPING.items():
                if any(kw in option_lower for kw in keywords):
                    score_updates[style_id] += 1.0  # Mỗi lần khớp từ khóa, cộng 1 điểm

        # Lọc ra các style có điểm > 0 để update
        styles_to_update = {k: v for k, v in score_updates.items() if v > 0}
        if not styles_to_update:
            return

        # 2. Upsert (Cập nhật hoặc Thêm mới) vào Database sử dụng PostgreSQL INSERT ON CONFLICT
        for style_id, added_score in styles_to_update.items():
            stmt = insert(UserStyle).values(
                user_id=user_id,
                style_id=style_id,
                score=added_score
            )

            # Nếu đã tồn tại cặp user_id + style_id -> CỘNG THÊM điểm
            stmt = stmt.on_conflict_do_update(
                index_elements=['user_id', 'style_id'],
                set_={
                    'score': UserStyle.score + added_score,
                    'updated_at': func.now()
                }
            )
            db.execute(stmt)

        db.commit()