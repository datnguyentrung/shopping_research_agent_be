import asyncio
import logging
import os
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Form, Depends
from sse_starlette import EventSourceResponse
from sqlalchemy.ext.asyncio import AsyncSession
from agentops.sdk.decorators import trace, operation

from app.core.security import get_db_session, get_current_user_optional
from app.schemas.ui_chunks import A2UIChunk, MessageChunk, DoneChunk, ErrorChunk
from app.services.agent_ops.chat_context import set_agentops_chat_context
from app.services.virtual_try_on.personalized_recommendation_service import (
    get_personalized_outfit_recommendations_stream,
)
from app.utils.download_image_from_url import download_image_from_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/recommend", tags=["outfit-recommendation"])


@router.post("")
async def recommend_outfit(
    person_image_url: Optional[str] = Form(None),
    product_image_url: Optional[str] = Form(None),
    product_name: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db_session),
    current_user: Optional[UUID] = Depends(get_current_user_optional),
) -> EventSourceResponse:
    """
    Stream SSE các trạng thái tiến trình khi gợi ý trang phục.

    Các chunk trả về theo chuẩn A2UIChunk / MessageChunk / DoneChunk / ErrorChunk
    để FE dùng useSSEChat xử lý giống hệt luồng chat.
    """
    trace_id = f"outfit_{current_user or 'guest'}"

    @operation(name="StreamOutfitRecommendationEvents")
    async def _event_generator():
        set_agentops_chat_context(
            session_id=trace_id,
            phase="OUTFIT_RECOMMENDATION",
            chat_message=product_name,
            extra={
                "agentops.workflow": "recommend_outfit",
                "user_id": current_user or "guest",
                "product_name": product_name,
            },
        )
        is_person_image_temp = False
        person_image_path = person_image_url

        # ── Validation ──
        if not person_image_url:
            yield {
                "data": ErrorChunk(error="person_image_url là bắt buộc.").model_dump_json()
            }
            yield {"data": "[DONE]"}
            return

        try:
            # ── 5%: Bắt đầu ──
            yield {
                "data": A2UIChunk(
                    a2ui={
                        "type": "a2ui_processing_status",
                        "data": {
                            "statusText": "🔍 Đang khởi động phân tích trang phục...",
                            "progressPercent": 5,
                        },
                    }
                ).model_dump_json()
            }

            # ── 15%: Tải ảnh người dùng ──
            if person_image_url.startswith("http://") or person_image_url.startswith("https://"):
                yield {
                    "data": A2UIChunk(
                        a2ui={
                            "type": "a2ui_processing_status",
                            "data": {
                                "statusText": "📥 Đang tải ảnh của bạn...",
                                "progressPercent": 15,
                            },
                        }
                    ).model_dump_json()
                }
                person_image_path = await download_image_from_url(person_image_url)
                is_person_image_temp = True

            async for chunk in get_personalized_outfit_recommendations_stream(
                db=db,
                user_id=current_user,
                user_image_path=person_image_path,
                product_image_url=product_image_url,
                product_name=product_name,
                trace_id=trace_id,
            ):
                yield {"data": chunk.model_dump_json()}

            yield {"data": DoneChunk().model_dump_json()}
            yield {"data": "[DONE]"}

        except Exception as e:
            logger.error("[recommend_outfit stream] Lỗi: %s", str(e), exc_info=True)
            yield {
                "data": ErrorChunk(error=str(e)).model_dump_json()
            }
            yield {"data": "[DONE]"}

        finally:
            if is_person_image_temp and person_image_path and os.path.exists(person_image_path):
                try:
                    os.remove(person_image_path)
                except Exception as cleanup_err:
                    logger.warning("[recommend_outfit] Cleanup lỗi: %s", cleanup_err)

    @trace(name="OutfitRecommendationWorkflow")
    async def _run_traced_workflow(output_queue):
        set_agentops_chat_context(
            session_id=trace_id,
            phase="OUTFIT_RECOMMENDATION",
            chat_message=product_name,
            extra={
                "agentops.workflow": "recommend_outfit",
                "user_id": current_user or "guest",
                "product_name": product_name,
            },
        )
        try:
            async for event in _event_generator():
                await output_queue.put(event)
        finally:
            await output_queue.put(None)

    async def _traced_event_generator():
        output_queue = asyncio.Queue()
        workflow_task = asyncio.create_task(_run_traced_workflow(output_queue))

        try:
            while True:
                event = await output_queue.get()
                if event is None:
                    break
                yield event

            if workflow_task.done():
                workflow_error = workflow_task.exception()
                if workflow_error:
                    raise workflow_error
        finally:
            if not workflow_task.done():
                workflow_task.cancel()
                try:
                    await workflow_task
                except asyncio.CancelledError:
                    pass

    return EventSourceResponse(
        _traced_event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
