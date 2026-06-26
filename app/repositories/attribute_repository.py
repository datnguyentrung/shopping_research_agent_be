from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.attribute import Attribute
from .base import BaseRepository


class AttributeRepository(BaseRepository[Attribute]):
    """Repository for Attribute models."""

    def __init__(self, db: AsyncSession):
        super().__init__(db, Attribute)

    async def get_by_name(self, name: str) -> Optional[Attribute]:
        stmt = select(Attribute).where(Attribute.name == name)
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def list(self, *, skip: int = 0, limit: int = 100) -> list[Attribute]:
        stmt = select(Attribute)
        if skip:
            stmt = stmt.offset(skip)
        if limit:
            stmt = stmt.limit(limit)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())
