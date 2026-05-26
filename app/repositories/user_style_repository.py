from typing import List
from uuid import UUID

from app.entities.user_style import UserStyle
from app.models.ui_chunks import SearchRequest
from app.repositories.base import BaseRepository

from sqlalchemy.orm import Session

from app.schema.product_schemas import RecommendRequest, CapturedData
from app.services.vertex_search import vertex_search


class UserStyleRepository(BaseRepository[UserStyle]):
    """Repository quản lý chi tiết từng dòng tin nhắn."""

    def __init__(self, db: Session):
        super().__init__(db, UserStyle)

    def get_top_3_style_by_user_id(self, user_id: UUID) -> list[type[UserStyle]]:
        """Lấy top 3 style có điểm cao nhất của user."""
        return (
            self.db.query(UserStyle)
            .filter(UserStyle.user_id == user_id)
            .order_by(UserStyle.score.desc())
            .limit(3)
            .all()
        )

    async def get_personalized_recommendations(
            self, user_id: UUID, req: RecommendRequest
    ) -> List[CapturedData]:
        from app.services.search_service import run_parallel_searches  # tránh circular
        from app.services.reranker_service import rank_products_with_llm_stream

        # 1. Lấy Top 3 styles
        top_styles = self.get_top_3_style_by_user_id(user_id)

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