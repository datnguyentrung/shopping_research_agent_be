# app/api/outfit_recommendation_route.py

import os
import tempfile
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, File, Form, UploadFile, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.security import get_db_session, get_current_user_optional
from app.schema.recommendation_schemas import PersonalizedRecommendationResponse
from app.services.virtual_try_on.personalized_recommendation_service import (
    get_personalized_outfit_recommendations,
)

router = APIRouter(prefix="/outfit", tags=["outfit-recommendation"])


@router.post(
    "/recommend",
    response_model=list[PersonalizedRecommendationResponse],
    summary="Gợi ý trang phục cá nhân hóa",
)
async def recommend_outfit(
    # ── Required ──
    person_image: UploadFile = File(..., description="Ảnh người dùng (bắt buộc)"),
    # ── Optional ──
    product_image_url: Optional[str] = Form(
        None, description="URL ảnh sản phẩm (áo hoặc quần)"
    ),
    product_name: Optional[str] = Form(
        None, description="Tên sản phẩm nếu không có URL ảnh"
    ),
    # ── Auth & DB ──
    db: Session = Depends(get_db_session),
    current_user: Optional[UUID] = Depends(get_current_user_optional),
):
    """
    **Luồng hoạt động:**

    - **Có `product_image_url` hoặc `product_name`:**
      Vision Agent phân tích category → tìm đồ *phối*.
      Upper-body → Lower-body | Lower-body → Upper-body | Dress → cả 2.

    - **Không có sản phẩm:**
      Tìm cả Upper-body và Lower-body dựa trên style của người dùng (chạy song song).

    Mỗi category trả về **5–10 sản phẩm** đã được AI rerank.
    """
    if not product_image_url and not product_name:
        if current_user is None:
            # Guest không có style data → vẫn cho chạy nhưng không cá nhân hóa
            pass

    # Lưu ảnh người dùng xuống temp file
    _, ext = os.path.splitext(person_image.filename or ".jpg")
    with tempfile.NamedTemporaryFile(delete=False, suffix=ext or ".jpg") as tmp:
        tmp.write(await person_image.read())
        person_path = tmp.name

    try:
        results = await get_personalized_outfit_recommendations(
            db=db,
            user_id=current_user,
            user_image_path=person_path,
            product_image_url=product_image_url,
            product_name=product_name,
            trace_id=str(current_user) if current_user else "guest",
        )
    finally:
        if os.path.exists(person_path):
            os.remove(person_path)

    if not results:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy sản phẩm phù hợp. Vui lòng thử lại với từ khóa khác.",
        )

    return results