from typing import List
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert

from app.core.config import STYLE_KEYWORD_MAPPING
from app.entities.user_style import UserStyle
from app.repositories.user_style_repository import UserStyleRepository


class StyleScoringService:
    @staticmethod
    def update_user_style_score(db: Session, user_id: UUID, selected_options: List[str], weight: float = 1.0):
        """
        Nghiệp vụ: Tính toán điểm style_core cho user dựa trên các options họ chọn.
        """
        if not user_id or not selected_options:
            return

        # 1. Tính toán điểm cộng dồn cho mỗi style
        score_updates = {style: 0.0 for style in STYLE_KEYWORD_MAPPING.keys()}

        for option in selected_options:
            option_lower = str(option).lower()
            for style_id, keywords in STYLE_KEYWORD_MAPPING.items():
                if any(kw in option_lower for kw in keywords):
                    # Nhân với trọng số (weight) thay vì fix cứng 1.0
                    score_updates[style_id] += (1.0 * weight)

                    # Lọc ra các style có điểm > 0
        styles_to_update = {k: v for k, v in score_updates.items() if v > 0}

        # 2. Đẩy xuống Repository để tương tác DB
        if styles_to_update:
            repo = UserStyleRepository(db)
            repo.bulk_upsert_scores(user_id=user_id, styles_to_update=styles_to_update)