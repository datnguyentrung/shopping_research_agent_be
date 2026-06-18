import re
from typing import List
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import STYLE_KEYWORD_MAPPING
from app.repositories.user_style_repository import UserStyleRepository

# Pre-compile word-boundary patterns cho từng style (chỉ compile 1 lần khi import)
_STYLE_PATTERNS = {
    style: [re.compile(r'\b' + re.escape(kw) + r'\b') for kw in keywords]
    for style, keywords in STYLE_KEYWORD_MAPPING.items()
}


class StyleScoringService:
    @staticmethod
    async def update_user_style_score(db: AsyncSession, user_id: UUID, selected_options: List[str], weight: float = 1.0):
        """
        Nghiệm vụ: Tính toán điểm style_core cho user dựa trên các options họ chọn.
        Dùng word-boundary matching (\b) thay vì substring để tránh false positive.
        """
        if not user_id or not selected_options:
            return

        # 1. Tính toán điểm cộng dồn cho mỗi style
        score_updates = {style: 0.0 for style in STYLE_KEYWORD_MAPPING.keys()}

        for option in selected_options:
            option_lower = str(option).lower()
            for style_id, patterns in _STYLE_PATTERNS.items():
                if any(p.search(option_lower) for p in patterns):
                    score_updates[style_id] += (1.0 * weight)

        # Lọc ra các style có điểm > 0
        styles_to_update = {k: v for k, v in score_updates.items() if v > 0}

        # 2. Đẩy xuống Repository để tương tác DB
        if styles_to_update:
            repo = UserStyleRepository(db)
            await repo.bulk_upsert_scores(user_id=user_id, styles_to_update=styles_to_update)
