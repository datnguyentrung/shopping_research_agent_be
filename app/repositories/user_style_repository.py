from typing import List
from uuid import UUID

from app.entities.user_style import UserStyle
from app.repositories.base import BaseRepository

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert

from app.schemas.product_schemas import RecommendRequest, CapturedData
from app.services.search.search_service import run_parallel_searches  # tránh circular
from app.services.search.reranker_service import rank_products_with_llm_stream


class UserStyleRepository(BaseRepository[UserStyle]):
    """Repository quản lý chi tiết từng dòng tin nhắn."""

    def __init__(self, db: AsyncSession):
        super().__init__(db, UserStyle)

    async def get_top_3_style_by_user_id(self, user_id: UUID) -> list[UserStyle]:
        """Lấy top 3 style có điểm cao nhất của user."""
        stmt = (
            select(UserStyle)
            .where(UserStyle.user_id == user_id)
            .order_by(UserStyle.score.desc())
            .limit(3)
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_personalized_recommendations(
            self, user_id: UUID, req: RecommendRequest
    ) -> List[CapturedData]:

        # 1. Lấy Top 3 styles
        top_styles = await self.get_top_3_style_by_user_id(user_id)

        # 2. Build semantic query
        style_context = (
            " ".join(s.style_id for s in top_styles) if top_styles else ""
        )
        if req.target_item:
            query = f"{req.target_item} {style_context} phối với {req.product_name}".strip()
        else:
            query = f"{req.product_name} theo phong cách {style_context}".strip()

        # 3. Parallel search: Vertex + Serper (thay thế perform_search cũ)
        raw_products = await run_parallel_searches(keyword_vi=query)

        # 4. Rerank
        ranked: list[CapturedData] = []
        async for product in rank_products_with_llm_stream(
                filtered_products=raw_products,
                user_message=query,
                answers=[{"selected_options": [s.style_id for s in top_styles]}],
        ):
            ranked.append(product)
            if len(ranked) >= req.limit:
                break

        return ranked

    async def bulk_upsert_scores(self, user_id: UUID, styles_to_update: dict[str, float], decay_factor: float = 0.8) -> None:
        if not styles_to_update:
            return

        values_to_insert = [
            {"user_id": user_id, "style_id": style_id, "score": score}
            for style_id, score in styles_to_update.items()
        ]

        stmt = insert(self.model).values(values_to_insert)

        # LOGIC QUAN TRỌNG: Score = (Score_cũ * Decay) + Score_mới
        stmt = stmt.on_conflict_do_update(
            index_elements=['user_id', 'style_id'],
            set_={
                'score': (self.model.score * decay_factor) + stmt.excluded.score,
                'updated_at': func.now()
            }
        )

        await self.db.execute(stmt)
        await self.db.commit()
