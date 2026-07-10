import os
import base64
import asyncio
import logging
from uuid import UUID

from google.genai import types
from openai import OpenAI
from app.services.agent_ops.decorators import trace, operation

from app.entities.virtual_try_on import VirtualTryOnStatus
from app.repositories.virtual_try_on_repository import VirtualTryOnRepository
from app.services import redis_service
from app.core.database import AsyncSessionLocal
from app.services.supabase_storage_service import upload_base64_to_supabase
from app.services.virtual_try_on.vto_ws_manager import vto_ws_manager
from app.core.config import settings

from app.core.artifacts import artifact_service
from app.services.agent_ops.chat_context import (
    set_agentops_chat_context,
    apply_agentops_span_attributes,
    update_agentops_trace_tags,
)
from app.services.agent_ops.token_usage_normalizer import set_agentops_llm_usage_from_response
from app.services.llm.garment_analyzer_service import generate_dynamic_garment_des

logger = logging.getLogger(__name__)

client = OpenAI(
    base_url="https://openrouter.ai/api/v1",
    api_key=settings.OPENROUTER_API_KEY,
)


def encode_image_to_base64(image_path: str) -> str:
    with open(image_path, "rb") as img_file:
        return base64.b64encode(img_file.read()).decode('utf-8')


# ==========================================
# BACKGROUND TASK: FLUX.2 KLEIN + VISION AGENT + ADK ARTIFACTS
# ==========================================
@trace(name="VirtualTryOnWorkflow")
async def run_vto_background_task(
        user_id: str,
        request_id: str,
        try_on_id: UUID,
        person_path: str,
        garment_path: str,
        is_garment_temp: bool,
        product_name: str):
    set_agentops_chat_context(
        session_id=request_id,
        phase="VTO_BACKGROUND",
        chat_message=product_name,
        extra={
            "agentops.workflow": "VirtualTryOnWorkflow",
            "shopping.user_id": user_id or "guest",
            "vto.request_id": request_id,
            "vto.try_on_id": try_on_id,
            "vto.product_name": product_name,
            "route": "/fire",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWorkflow",
            "request_id": request_id,
            "job_id": request_id,
            "stage": "background_job",
            "model": "black-forest-labs/flux.2-klein-4b",
            "provider": "openrouter",
        },
    )
    apply_agentops_span_attributes(
        operation_name="VirtualTryOnWorkflow",
        extra={
            "operation": "VirtualTryOnWorkflow",
            "request_id": request_id,
            "job_id": request_id,
            "try_on_id": str(try_on_id),
            "route": "/fire",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWorkflow",
            "stage": "background_job",
            "model": "black-forest-labs/flux.2-klein-4b",
            "provider": "openrouter",
        },
    )
    update_agentops_trace_tags(
        session_id=request_id,
        phase="VTO_BACKGROUND",
        workflow="VirtualTryOnWorkflow",
        user_id=str(user_id) if user_id else "guest",
        extra_tags=["route:/fire", "status:started"],
        extra_metadata={
            "operation": "VirtualTryOnWorkflow",
            "status": "started",
            "route": "/fire",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWorkflow",
            "request_id": request_id,
            "job_id": request_id,
            "try_on_id": str(try_on_id),
            "stage": "background_job",
            "model": "black-forest-labs/flux.2-klein-4b",
            "provider": "openrouter",
        },
    )
    try:
        logger.info(f"[{request_id}] Bắt đầu xử lý chuỗi Virtual Try-On phối hợp...")

        # 1. GỌI VISION AGENT ĐỂ BÓC TÁCH THUỘC TÍNH SẢN PHẨM
        logger.info(f"[{request_id}] Đang phân tích thuộc tính trang phục...")
        @operation(name="AnalyzeVtoGarment")
        async def _analyze_vto_garment():
            return await generate_dynamic_garment_des(garment_path, product_name)

        dynamic_prompt, category, marketing_message = await _analyze_vto_garment()
        logger.info(f"[{request_id}] AI đã hiểu sản phẩm: {dynamic_prompt}")

        # Xác định vùng thay thế dựa trên danh mục
        if category == "Upper-body":
            change_instruction = "Chỉ thay thế phần ÁO, tuyệt đối GIỮ NGUYÊN QUẦN và phụ kiện hiện có của người mẫu."
        elif category == "Lower-body":
            change_instruction = "Chỉ thay thế phần QUẦN/VÁY, tuyệt đối GIỮ NGUYÊN ÁO và phụ kiện hiện có của người mẫu."
        else:
            change_instruction = "Thay thế trang phục phù hợp."

        # Cấu trúc prompt chung dùng cho cả Gemini và Flux
        vto_instruction = (
            f"Bạn là một chuyên gia Virtual Try-On cao cấp. Nhiệm vụ: Mặc sản phẩm ở ảnh 2 cho người ở ảnh 1.\n"
            f"Yêu cầu nghiêm ngặt:\n"
            f"1. {change_instruction}\n"
            f"2. GIỮ NGUYÊN khuôn mặt, kiểu tóc, làn da, hình xăm (nếu có) và bối cảnh.\n"
            f"3. TUYỆT ĐỐI GIỮ NGUYÊN TỈ LỆ KHUNG HÌNH (ASPECT RATIO) và kích thước của người trong ảnh 1.\n"
            f"4. Sản phẩm mới cần được render chính xác: '{dynamic_prompt}'.\n"
            f"5. Đảm bảo nếp gấp vải và bóng đổ tự nhiên trên cơ thể người mẫu."
        )

        result_data_uri = None

        # ==========================================
        # DÙNG FLUX (OPENROUTER)
        # ==========================================
        logger.info(f"🚨 [{request_id}] Sử dụng model FLUX.2 Klein 4B từ OpenRouter làm tính năng này...")

        person_b64 = encode_image_to_base64(person_path)
        garment_b64 = encode_image_to_base64(garment_path)

        prompt_content = [
            {"type": "text", "text": vto_instruction},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{person_b64}"}},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{garment_b64}"}}
        ]

        def call_openrouter():
            return client.chat.completions.create(
                model="black-forest-labs/flux.2-klein-4b",
                messages=[{"role": "user", "content": prompt_content}],
                extra_body={"modalities": ["image"]}
            )

        @operation(name="RunVirtualTryOnModel")
        async def _generate_virtual_try_on_image():
            apply_agentops_span_attributes(
                operation_name="RunVirtualTryOnModel",
                extra={
                    "operation": "RunVirtualTryOnModel",
                    "request_id": request_id,
                    "job_id": request_id,
                    "try_on_id": str(try_on_id),
                    "model": "black-forest-labs/flux.2-klein-4b",
                    "provider": "openrouter",
                    "domain": "virtual_try_on",
                    "stage": "background_job",
                },
            )
            response = await asyncio.to_thread(call_openrouter)
            try:
                set_agentops_llm_usage_from_response(
                    response,
                    model="black-forest-labs/flux.2-klein-4b",
                    provider="openrouter",
                )
            except Exception as usage_err:
                logger.warning(
                    "[%s] Failed to attach OpenRouter usage metadata: %s",
                    request_id,
                    usage_err,
                    exc_info=True,
                )
            return response

        response = await _generate_virtual_try_on_image()
        response_message = response.choices[0].message
        message_dict = response_message.model_dump()

        if "images" in message_dict and message_dict["images"]:
            result_data_uri = message_dict["images"][0].get('image_url', {}).get('url')
        elif getattr(response_message, 'images', None):
            result_data_uri = response_message.images[0]['image_url']['url']

        if not result_data_uri:
            raise ValueError("Flux không thể trả về ảnh.")

        # ==========================================
        # [NEW] XỬ LÝ ẢNH BẰNG ADK ARTIFACT SERVICE
        # ==========================================
        # Tách lấy bytes thuần từ Data URI do OpenRouter trả về
        encoded_data = result_data_uri.split(",", 1)[1] if "," in result_data_uri else result_data_uri
        image_bytes = base64.b64decode(encoded_data)

        # Chuyển thành định dạng chuẩn của ADK (types.Part)
        artifact_part = types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")

        # Phân loại thư mục lưu trữ theo user_id
        folder = str(user_id) if user_id else "guests"
        filename = f"{folder}/vto_{try_on_id.hex}.jpg"

        # Giao việc quản lý, upload, và versioning cho ArtifactService
        @operation(name="SaveVirtualTryOnArtifact")
        async def _save_virtual_try_on_artifact():
            apply_agentops_span_attributes(
                operation_name="SaveVirtualTryOnArtifact",
                extra={
                    "operation": "SaveVirtualTryOnArtifact",
                    "request_id": request_id,
                    "job_id": request_id,
                    "try_on_id": str(try_on_id),
                    "route": "/fire",
                    "domain": "virtual_try_on",
                    "stage": "background_job",
                },
            )
            return await artifact_service.save_artifact(
                filename=filename,
                artifact=artifact_part
            )

        saved_artifact = await _save_virtual_try_on_artifact()

        # URI trả về từ ArtifactService chính là Public URL
        public_image_url = saved_artifact.file_data.file_uri

        # ==========================================
        # ĐỒNG BỘ KẾT QUẢ RA DATABASE & WS
        # ==========================================
        @operation(name="PersistVTOHistory")
        async def _persist_vto_history():
            apply_agentops_span_attributes(
                operation_name="PersistVTOHistory",
                extra={
                    "operation": "PersistVTOHistory",
                    "request_id": request_id,
                    "job_id": request_id,
                    "try_on_id": str(try_on_id),
                    "route": "/fire",
                    "domain": "virtual_try_on",
                    "stage": "background_job",
                },
            )
            async with AsyncSessionLocal() as db:
                repo = VirtualTryOnRepository(db)
                await repo.update_status(
                    try_on_id=try_on_id,
                    status=VirtualTryOnStatus.COMPLETED,
                    image_url=public_image_url,
                    description=marketing_message
                )

        await _persist_vto_history()
        logger.info(f"[✅ Hoàn tất DB] Trạng thái COMPLETED cho try_on_id: {try_on_id}")

        updated_data = await redis_service.update_vto_hash(
            request_id=request_id,
            updates={
                "status": "completed",
                "result_url": public_image_url,
                "marketing_message": marketing_message
            }
        )
        set_agentops_chat_context(
            session_id=request_id,
            phase="VTO_COMPLETED",
            chat_message=product_name,
            extra={
                "agentops.workflow": "VirtualTryOnWorkflow",
                "shopping.user_id": user_id or "guest",
                "vto.request_id": request_id,
                "vto.try_on_id": try_on_id,
                "vto.category": category,
                "vto.result_url": public_image_url,

                "route": "/fire",
                "domain": "virtual_try_on",
                "workflow_name": "VirtualTryOnWorkflow",
                "request_id": request_id,
                "job_id": request_id,
                "stage": "background_job",
                "model": "black-forest-labs/flux.2-klein-4b",
                "provider": "openrouter",
            },
        )
        apply_agentops_span_attributes(
            operation_name="VTOCompleted",
            extra={
                "operation": "VTOCompleted",
                "request_id": request_id,
                "job_id": request_id,
                "try_on_id": str(try_on_id),
                "route": "/fire",
                "domain": "virtual_try_on",
                "stage": "background_job",
            },
        )
        update_agentops_trace_tags(
            session_id=request_id,
            phase="VTO_COMPLETED",
            workflow="VirtualTryOnWorkflow",
            user_id=str(user_id) if user_id else "guest",
            extra_tags=["route:/fire", "status:ok"],
            extra_metadata={
                "operation": "VTOCompleted",
                "status": "ok",
                "route": "/fire",
                "domain": "virtual_try_on",
                "workflow_name": "VirtualTryOnWorkflow",
                "request_id": request_id,
                "job_id": request_id,
                "try_on_id": str(try_on_id),
                "category": category,
                "result_url": public_image_url,
                "stage": "background_job",
                "model": "black-forest-labs/flux.2-klein-4b",
                "provider": "openrouter",
            },
        )
        await vto_ws_manager.send_vto_result(request_id, updated_data)

    except Exception as e:
        error_msg = str(e)
        set_agentops_chat_context(
            session_id=request_id,
            phase="VTO_ERROR",
            chat_message=product_name,
            extra={
                "agentops.workflow": "VirtualTryOnWorkflow",
                "shopping.user_id": user_id or "guest",
                "vto.request_id": request_id,
                "vto.try_on_id": try_on_id,
                "vto.error": error_msg,

                "route": "/fire",
                "domain": "virtual_try_on",
                "workflow_name": "VirtualTryOnWorkflow",
                "request_id": request_id,
                "job_id": request_id,
                "stage": "background_job",
                "model": "black-forest-labs/flux.2-klein-4b",
                "provider": "openrouter",
            },
        )
        update_agentops_trace_tags(
            session_id=request_id,
            phase="VTO_ERROR",
            workflow="VirtualTryOnWorkflow",
            user_id=str(user_id) if user_id else "guest",
            extra_tags=["route:/fire", "status:error"],
            extra_metadata={
                "operation": "VirtualTryOnWorkflow",
                "status": "error",
                "route": "/fire",
                "domain": "virtual_try_on",
                "workflow_name": "VirtualTryOnWorkflow",
                "request_id": request_id,
                "job_id": request_id,
                "try_on_id": str(try_on_id),
                "stage": "background_job",
                "model": "black-forest-labs/flux.2-klein-4b",
                "provider": "openrouter",
                "error": error_msg,
            },
        )
        logger.error(f"[❌ THẤT BẠI DIỆN RỘNG] Request {request_id} lỗi hoàn toàn: {error_msg}")

        try:
            async with AsyncSessionLocal() as db:
                repo = VirtualTryOnRepository(db)
                await repo.update_status(try_on_id=try_on_id, status=VirtualTryOnStatus.REJECTED, error=error_msg)
        except Exception as db_err:
            logger.error(f"[❌ LỖI DB] Cập nhật thất bại: {db_err}")

        updated_data = await redis_service.update_vto_hash(
            request_id=request_id,
            updates={"status": "error", "error": error_msg}
        )
        await vto_ws_manager.send_vto_result(request_id, updated_data)

    finally:
        if os.path.exists(person_path):
            os.remove(person_path)
        if is_garment_temp and os.path.exists(garment_path):
            os.remove(garment_path)

