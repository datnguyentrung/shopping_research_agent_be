import base64
import os
import tempfile
import uuid
from typing import List

from fastapi import APIRouter, Form, UploadFile, File, BackgroundTasks, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from app.services.agent_ops.decorators import trace, operation

from app.core.security import get_db_session
from app.entities.virtual_try_on import VirtualTryOnStatus
from app.repositories.virtual_try_on_repository import VirtualTryOnRepository
from app.schemas.virtual_schemas import VirtualTryOnSchema
from app.services import redis_service
from app.services.agent_ops.chat_context import (
    set_agentops_chat_context,
    apply_agentops_span_attributes,
    update_agentops_trace_tags,
)
from app.services.virtual_try_on.vto_service import run_vto_background_task
from app.utils.download_image_from_url import download_image_from_url
from app.utils.sanitize_and_standardize_image import sanitize_and_standardize_image
from app.utils.time_to_live_utils import random_one_week
from app.core.security import get_current_user_optional
router = APIRouter()

# ==========================================
# MAIN ROUTE: KÍCH HOẠT VTO
# ==========================================
@router.post("/fire")
@trace(name="VirtualTryOnWorkflow")
async def fire_vto_request(
        background_tasks: BackgroundTasks,  # Thêm BackgroundTasks
        person_image_file: UploadFile = File(...), # File ảnh người dùng upload lên
        product_file_path: str = Form(...), # Có thể là URL hoặc Base64
        product_url: str = Form(...),   # Link đến sản phẩm
        product_name: str = Form(...),  # Tên sản phẩm
        product_price: float | None = Form(None), # Giá sản phẩm
        db: AsyncSession = Depends(get_db_session),
        current_user_id = Depends(get_current_user_optional)
):
    request_id = str(uuid.uuid4())  # Tự sinh ID vì không còn lấy từ Fal.ai nữa
    set_agentops_chat_context(
        session_id=request_id,
        phase="VTO_REQUEST",
        chat_message=product_name,
        extra={
            "agentops.workflow": "VirtualTryOnWorkflow",
            "shopping.user_id": current_user_id or "guest",
            "vto.request_id": request_id,
            "vto.product_name": product_name,
            "vto.product_url": product_url,
            "route": "/fire",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWorkflow",
            "request_id": request_id,
            "stage": "http_enqueue",
            "model": "black-forest-labs/flux.2-klein-4b",
        },
    )
    apply_agentops_span_attributes(
        operation_name="fire_vto_request",
        extra={
            "operation": "fire_vto_request",
            "request_id": request_id,
            "route": "/fire",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWorkflow",
            "stage": "http_enqueue",
            "model": "black-forest-labs/flux.2-klein-4b",
        },
    )
    update_agentops_trace_tags(
        session_id=request_id,
        phase="VTO_REQUEST",
        workflow="VirtualTryOnWorkflow",
        user_id=str(current_user_id) if current_user_id else "guest",
        extra_tags=["route:/fire", "status:started"],
        extra_metadata={
            "operation": "VirtualTryOnWorkflow",
            "status": "started",
            "route": "/fire",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWorkflow",
            "request_id": request_id,
            "stage": "http_enqueue",
            "model": "black-forest-labs/flux.2-klein-4b",
            "provider": "openrouter",
        },
    )
    @operation(name="ValidateVTORequest")
    async def _validate_vto_request() -> None:
        apply_agentops_span_attributes(
            operation_name="ValidateVTORequest",
            extra={
                "operation": "ValidateVTORequest",
                "request_id": request_id,
                "route": "/fire",
                "domain": "virtual_try_on",
                "workflow_name": "VirtualTryOnWorkflow",
                "stage": "http_enqueue",
            },
        )

    await _validate_vto_request()

    def _mark_vto_error(operation_name: str, error: str) -> None:
        update_agentops_trace_tags(
            session_id=request_id,
            phase="VTO_ERROR",
            workflow="VirtualTryOnWorkflow",
            user_id=str(current_user_id) if current_user_id else "guest",
            extra_tags=["route:/fire", "status:error"],
            extra_metadata={
                "operation": operation_name,
                "status": "error",
                "route": "/fire",
                "domain": "virtual_try_on",
                "workflow_name": "VirtualTryOnWorkflow",
                "request_id": request_id,
                "stage": "http_enqueue",
                "model": "black-forest-labs/flux.2-klein-4b",
                "provider": "openrouter",
                "error": error,
            },
        )

    # 1. Lưu file ảnh người dùng (UploadFile) xuống ổ cứng tạm
    _, ext = os.path.splitext(person_image_file.filename)
    with tempfile.NamedTemporaryFile(delete=False, suffix=ext or ".jpg") as temp_person:
        content = await person_image_file.read()
        temp_person.write(content)
        person_path = temp_person.name

    # --> CHUẨN HÓA ẢNH NGƯỜI
    try:
        person_path = sanitize_and_standardize_image(person_path)
    except ValueError as e:
        _mark_vto_error("SanitizeInputImages", str(e))
        raise HTTPException(status_code=400, detail=f"Ảnh người dùng lỗi: {str(e)}")

    # 2. Xử lý đường dẫn áo (Link Web HOẶC Base64)
    is_garment_temp = False
    garment_path = product_file_path

    # Biến này để lưu vào DB (tránh lưu file tạm /tmp hoặc chuỗi Base64 khổng lồ)
    db_product_image_url = product_file_path

    if product_file_path.startswith("http://") or product_file_path.startswith("https://"):
        # Nhánh 1: Nếu là URL Web
        garment_path = await download_image_from_url(product_file_path)
        is_garment_temp = True
        db_product_image_url = product_file_path  # Lưu URL gốc vào DB

    elif product_file_path.startswith("data:image") or len(product_file_path) > 1000:
        # Nhánh 2: Nhận diện Base64 (có tiền tố data:image hoặc chuỗi rất dài)
        try:
            # Tách lấy phần data đằng sau dấu phẩy (nếu có)
            base64_data = product_file_path.split(",", 1)[1] if "," in product_file_path else product_file_path
            img_data = base64.b64decode(base64_data)

            # Ghi Base64 ra thành file ảnh tạm trên ổ đĩa
            with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as temp_garment:
                temp_garment.write(img_data)
                garment_path = temp_garment.name

            is_garment_temp = True

            # 🔥 LƯU Ý DB: Không lưu cục Base64 vài MB vào DB để tránh tràn cột
            # Lưu 1 placeholder (hoặc nếu sau này rảnh, bạn upload luôn lên Supabase tại đây)
            db_product_image_url = "[Uploaded_Base64_Image]"

        except Exception as e:
            # Dọn rác ảnh person nếu giải mã base64 lỗi
            os.remove(person_path)
            _mark_vto_error("DecodeGarmentBase64", str(e))
            raise HTTPException(status_code=400, detail=f"Dữ liệu ảnh áo Base64 không hợp lệ: {str(e)}")

    if is_garment_temp:
        try:
            garment_path = sanitize_and_standardize_image(garment_path)
        except ValueError as e:
            # Dọn dẹp rác nếu áo bị lỗi
            if os.path.exists(person_path):
                os.remove(person_path)
            _mark_vto_error("SanitizeInputImages", str(e))
            raise HTTPException(status_code=400, detail=f"Ảnh sản phẩm lỗi: {str(e)}")

    # ==========================================
    # BƯỚC MỚI: LƯU VÀO DATABASE TRƯỚC
    # ==========================================
    @operation(name="CreateVirtualTryOnRecord")
    async def _create_try_on_record():
        apply_agentops_span_attributes(
            operation_name="CreateVirtualTryOnRecord",
            extra={
                "operation": "CreateVirtualTryOnRecord",
                "request_id": request_id,
                "route": "/fire",
                "domain": "virtual_try_on",
                "stage": "http_enqueue",
            },
        )
        repo = VirtualTryOnRepository(db)
        return await repo.create_try_on(
            user_id=current_user_id,
            product_path=product_url,
            product_name=product_name,
            product_image_url=db_product_image_url,
            product_price=product_price,
            status=VirtualTryOnStatus.PENDING
        )

    new_try_on_record = await _create_try_on_record()

    # 3. Lưu trạng thái 'pending' vào Redis (DÙNG HÀM HASH MỚI)
    await redis_service.init_vto_hash(
        request_id=request_id,
        ttl=random_one_week()
    )

    # 4. Lưu trạng thái 'pending' vào Redis
    await redis_service.init_vto_hash(
        request_id=request_id,
        ttl=random_one_week()
    )

    # 5. Giao việc cho Background Task chạy ngầm
    # Task ngầm này vẫn cần garment_path (là file /tmp) để đọc ảnh và ném cho AI.
    @operation(name="EnqueueVirtualTryOnJob")
    async def _enqueue_virtual_try_on_job() -> None:
        apply_agentops_span_attributes(
            operation_name="EnqueueVirtualTryOnJob",
            extra={
                "operation": "EnqueueVirtualTryOnJob",
                "request_id": request_id,
                "try_on_id": str(new_try_on_record.id),
                "route": "/fire",
                "domain": "virtual_try_on",
                "stage": "http_enqueue",
            },
        )
        background_tasks.add_task(
            run_vto_background_task,
            user_id=current_user_id,
            request_id=request_id,
            try_on_id=new_try_on_record.id,
            person_path=person_path,
            garment_path=garment_path,
            is_garment_temp=is_garment_temp,
            product_name=product_name
        )

    await _enqueue_virtual_try_on_job()

    update_agentops_trace_tags(
        session_id=request_id,
        phase="VTO_REQUEST",
        workflow="VirtualTryOnWorkflow",
        user_id=str(current_user_id) if current_user_id else "guest",
        extra_tags=["route:/fire", "status:ok"],
        extra_metadata={
            "operation": "EnqueueVirtualTryOnJob",
            "status": "ok",
            "route": "/fire",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWorkflow",
            "request_id": request_id,
            "try_on_id": str(new_try_on_record.id),
            "stage": "http_enqueue",
            "model": "black-forest-labs/flux.2-klein-4b",
            "provider": "openrouter",
        },
    )
    print(f"🔗 Đã kích hoạt VTO ngầm với ID: {request_id}")
    return {
        "request_id": request_id,
        "try_on_id": new_try_on_record.id
    }


@router.get("/vto-history", response_model=List[VirtualTryOnSchema])
@trace(name="VirtualTryOnHistoryWorkflow", tags=["virtual_try_on"])
async def get_by_user_id(
        db: AsyncSession = Depends(get_db_session),
        current_user_id=Depends(get_current_user_optional)
):
    session_id = f"vto_history_{current_user_id or 'guest'}"
    set_agentops_chat_context(
        session_id=session_id,
        phase="VTO_REQUEST",
        extra={
            "agentops.workflow": "VirtualTryOnHistoryWorkflow",
            "shopping.user_id": current_user_id or "guest",
            "route": "/vto-history",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnHistoryWorkflow",
            "request_id": session_id,
        },
    )
    apply_agentops_span_attributes(operation_name="GetVirtualTryOnHistory")
    update_agentops_trace_tags(
        session_id=session_id,
        phase="VTO_REQUEST",
        workflow="VirtualTryOnHistoryWorkflow",
        user_id=str(current_user_id) if current_user_id else "guest",
        extra_tags=["route:/vto-history", "status:started"],
        extra_metadata={
            "operation": "GetVirtualTryOnHistory",
            "status": "started",
            "route": "/vto-history",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnHistoryWorkflow",
            "request_id": session_id,
        },
    )
    repo = VirtualTryOnRepository(db)
    list_virtual_try_ons = await repo.get_by_user_id(current_user_id)

    # Không cần list comprehension [Schema.from_orm(x) for x in list],
    # FastAPI tự động map nhờ from_attributes=True trong Schema
    update_agentops_trace_tags(
        session_id=session_id,
        phase="VTO_REQUEST",
        workflow="VirtualTryOnHistoryWorkflow",
        user_id=str(current_user_id) if current_user_id else "guest",
        extra_tags=["route:/vto-history", "status:ok"],
        extra_metadata={
            "operation": "GetVirtualTryOnHistory",
            "status": "ok",
            "route": "/vto-history",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnHistoryWorkflow",
            "request_id": session_id,
            "result_count": len(list_virtual_try_ons),
        },
    )
    return list_virtual_try_ons

