
from __future__ import annotations

from typing import List
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.attribute import Attribute
from app.entities.category_attribute import CategoryAttribute
from app.repositories.base import BaseRepository


class CategoryAttributeRepository(BaseRepository[CategoryAttribute]):
    """Repository for CategoryAttribute models (join table)."""

    def __init__(self, db: AsyncSession):
        super().__init__(db, CategoryAttribute)

    async def get_inherited_attributes_cte(self, category_ids: List[str]) -> List[Attribute]:
        """
        Lấy thuộc tính trực tiếp của danh mục (Đã bỏ đệ quy kế thừa từ cha để tránh nhiễu logic).
        """
        if not category_ids:
            return []

        # 1. TÌM TRỰC TIẾP TỪ BẢNG NỐI: Chỉ lọc đúng category_ids truyền vào
        attr_subq = (
            select(
                CategoryAttribute.attribute_id,
                func.max(CategoryAttribute.is_core).label("max_core")
            )
            .where(CategoryAttribute.category_id.in_(category_ids))
            .group_by(CategoryAttribute.attribute_id)
            .subquery()
        )

        # 2. JOIN 1-1 BẢNG ATTRIBUTE: Để lấy tên và options ra
        final_q = (
            select(Attribute)
            .join(attr_subq, Attribute.id == attr_subq.c.attribute_id)
            .order_by(attr_subq.c.max_core.desc())
        )

        # Trả về list các object Attribute
        result = await self.db.execute(final_q)
        return list(result.scalars().all())

if __name__ == "__main__":
    import asyncio
    from app.core.database import AsyncSessionLocal

    async def _main():
        async with AsyncSessionLocal() as db:
            cateogory_repo = CategoryAttributeRepository(db)
            result = await cateogory_repo.get_inherited_attributes_cte(['1045830', '2419343011'])
            print("🚀 Kết quả Attribute kế thừa:")
            print(result)

    asyncio.run(_main())
