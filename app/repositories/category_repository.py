
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .base import BaseRepository
from ..entities.category import Category


class CategoryRepository(BaseRepository[Category]):
    """Repository for Category models."""

    def __init__(self, db: AsyncSession):
        super().__init__(db, Category)

    async def get_by_name(self, name: str) -> Optional[Category]:
        stmt = select(Category).where(Category.name == name)
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def get_by_parent_id(self, parent_id: str) -> list[Category]:
        stmt = select(Category).where(Category.parent_id == parent_id)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def list(
        self,
        *,
        parent_id: Optional[int] = None,
        level: Optional[int] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> list[Category]:
        stmt = select(Category)
        if parent_id is not None:
            stmt = stmt.where(Category.parent_id == parent_id)
        if level is not None:
            stmt = stmt.where(Category.level == level)
        if skip:
            stmt = stmt.offset(skip)
        if limit:
            stmt = stmt.limit(limit)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())
