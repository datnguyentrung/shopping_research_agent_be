import json
import time
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends
from sse_starlette import EventSourceResponse

from app.core.artifacts import artifact_service
from app.core.security import get_current_user_optional
from app.agents.adk_orchestrator import shopping_orchestrator  # Sẽ import instance của ADK Agent ở bước tiếp theofrom app.memory.session_store import session_service
from app.models.ui_chunks import ChatRequest, ErrorChunk, DoneChunk
from app.memory.session_store import session_service

# Import ADK
from google.adk.runners import Runner
from google.genai.types import Content, Part

router = APIRouter()

# Khởi tạo Runner chuẩn của ADK
runner = Runner(
    app_name="Shopping_Research_Agent",  # THÊM THAM SỐ NÀY
    agent=shopping_orchestrator,
    session_service=session_service,
    artifact_service=artifact_service
)


@router.post("/chat")
async def stream_chat(
        payload: ChatRequest,
        current_user: Optional[UUID] = Depends(get_current_user_optional),
) -> EventSourceResponse:
    async def _event_generator():
        trace_id = payload.sessionId or (str(current_user) if current_user else f"guest-{id(payload)}")

        try:
            # ADK xử lý multi-turn context và state persistence hoàn toàn tự động
            async for event in runner.run_async(
                    user_id=str(current_user) if current_user else "guest",
                    session_id=trace_id,
                    new_message=Content(parts=[Part(text=payload.message or "")])
            ):
                # Mapping ADK Events sang cấu trúc A2UI của hệ thống hiện tại để Frontend không bị gãy
                if event.is_final_response():
                    yield {"data": json.dumps({"type": "message", "content": event.content})}

                elif event.is_progress():
                    # Đẩy statusText và progressPercent về UI
                    yield {"data": json.dumps({
                        "type": "a2ui",
                        "a2ui": {
                            "type": "a2ui_processing_status",
                            "data": {"statusText": event.status, "progressPercent": event.progress}
                        }
                    })}

                # Việc hứng các custom chunks như form lựa chọn hay thẻ sản phẩm
                # sẽ được bắt thông qua structured outputs hoặc ADK artifacts ở phần sau.

            yield {"data": DoneChunk().model_dump_json(exclude_none=True, by_alias=True)}
            yield {"data": "[DONE]"}

        except Exception as exc:
            import traceback
            traceback.print_exc()
            yield {"data": ErrorChunk(error=str(exc)).model_dump_json()}
            yield {"data": "[DONE]"}

    return EventSourceResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )

@router.get("/chat/history/{session_id}")
async def get_chat_history(
    session_id: str,
    current_user: Optional[UUID] = Depends(get_current_user_optional),
):
    """
    Endpoint cho FE gọi khi load lại trang để vẽ lại lịch sử:
    Chỉ bao gồm câu hỏi gốc và báo cáo Final Summary.
    """
    session = await session_service.get_session(session_id)

    history = []
    if session and session.turns:
        for turn in session.turns:
            # Lọc bỏ các turn của tool/system, chỉ giữ lại user và model để vẽ UI
            if turn.role in ["user", "model"]:
                history.append({
                    "role": "assistant" if turn.role == "model" else "user",
                    "content": turn.text
                })

    return {
        "sessionId": session_id,
        "history": history
    }