from typing import Optional, List
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.virtual_try_on import VirtualTryOn, VirtualTryOnStatus
from app.repositories.base import BaseRepository, ModelType


class VirtualTryOnRepository(BaseRepository[VirtualTryOn]):
    """Repository quản lý các bản ghi Virtual Try-On."""

    def __init__(self, db: AsyncSession):
        super().__init__(db, VirtualTryOn)

    async def create_try_on(
            self,
            user_id: UUID,  # Ép kiểu UUID cho chuẩn
            product_path: str,
            product_name: str,
            product_image_url: str,
            product_price: float,
            status: VirtualTryOnStatus = VirtualTryOnStatus.PENDING,
            image_url: Optional[str] = None,
            error: Optional[str] = None
    ) -> VirtualTryOn:

        # Khởi tạo đối tượng
        db_obj = VirtualTryOn(
            user_id=user_id,
            product_path=product_path,
            product_name=product_name,
            product_image_url=product_image_url,
            product_price=product_price,
            status=status,
            image_url=image_url,
            error=error
        )

        # Thêm vào session và lưu xuống database
        self.db.add(db_obj)
        await self.db.commit()

        # Refresh để lấy lại ID và các trường auto-generated (như created_at)
        await self.db.refresh(db_obj)

        return db_obj

    # Thêm hàm update trạng thái để dùng ở Service
    async def update_status(
            self,
            try_on_id: UUID,
            status: VirtualTryOnStatus,
            description: Optional[str] = None,
            image_url: Optional[str] = None,
            error: Optional[str] = None
    ) -> Optional[ModelType]:
        db_obj = await self.get(try_on_id)
        if db_obj:
            db_obj.status = status
            if image_url:
                db_obj.image_url = image_url

            if description:
                db_obj.description = description

            if error:
                db_obj.error = error
            await self.db.commit()
            await self.db.refresh(db_obj)
        return db_obj

    async def get_by_user_id(
            self,
            user_id: UUID,
    ) -> list[VirtualTryOn]:
        stmt = select(self.model).where(self.model.user_id == user_id)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())
