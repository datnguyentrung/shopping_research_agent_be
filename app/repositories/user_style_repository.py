from typing import List
from uuid import UUID

from app.entities.user_style import UserStyle
from app.models.ui_chunks import SearchRequest
from app.repositories.base import BaseRepository

from sqlalchemy.orm import Session

from app.schema.product_schemas import RecommendRequest, CapturedData
from app.services.vertex_search import perform_search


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

    async def get_personalized_recommendations(self, user_id: UUID, req: RecommendRequest) -> List[CapturedData]:
        # 1. Lấy Top 3 styles
        top_styles = self.get_top_3_style_by_user_id(user_id)

        # 2. Xây dựng chuỗi phong cách có trọng số
        # Gợi ý: Dùng chính điểm số (score) để LLM hoặc Search Engine biết ưu tiên cái nào
        style_context = ""
        if top_styles:
            # Tạo chuỗi: "minimalist (ưu tiên cao), streetwear, athleisure"
            style_parts = [s.style_id for s in top_styles]
            style_context = f"phong cách {' , '.join(style_parts)}"

        # 3. Truy vấn Vertex AI (Semantic Query)
        # Bằng cách đưa cả 3 vào, mô hình Vector Search sẽ tìm những sản phẩm
        # nằm trong không gian giao thoa hoặc gần với 3 phong cách này nhất.
        if req.target_item:
            semantic_query = f"{req.target_item} {style_context} phối với {req.product_name}".strip()
        else:
            semantic_query = f"{req.product_name} theo {style_context}".strip()

        # 3. Gọi trực tiếp Vertex AI Search
        # Động cơ Vector Search của Vertex sẽ tự động hiểu ngữ nghĩa câu này
        # và tìm ra các Vector gần nhất mà không cần bạn code thuật toán matching.
        search_req = SearchRequest(
            keyword=semantic_query,
            category_filter=None  # Bạn có thể thêm filter danh mục nếu cần
        )

        raw_products = await perform_search(search_req)

        # Cắt lấy số lượng theo limit
        return raw_products[:req.limit]