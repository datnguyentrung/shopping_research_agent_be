import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.agent_ops.chat_context import (
    apply_agentops_span_attributes,
    set_agentops_chat_context,
    update_agentops_trace_tags,
)
from app.services.agent_ops.decorators import trace
from app.services.virtual_try_on.vto_ws_manager import vto_ws_manager

router = APIRouter()


_HEARTBEAT_EVENTS = {"ping", "pong", "heartbeat"}


def _is_vto_heartbeat_message(message: str) -> bool:
    normalized = (message or "").strip().lower()
    if normalized in _HEARTBEAT_EVENTS:
        return True

    try:
        payload = json.loads(message)
    except json.JSONDecodeError:
        return False

    if not isinstance(payload, dict):
        return False

    event_type = payload.get("type") or payload.get("event")
    return isinstance(event_type, str) and event_type.strip().lower() in _HEARTBEAT_EVENTS


@trace(name="VirtualTryOnWebSocketWorkflow", tags=["virtual_try_on", "websocket"])
async def _trace_websocket_event(
    *,
    request_id: str,
    event_name: str,
    message_preview: str | None = None,
) -> None:
    connection_id = f"ws_{request_id}"
    set_agentops_chat_context(
        session_id=request_id,
        phase="VTO_WS",
        extra={
            "agentops.workflow": "VirtualTryOnWebSocketWorkflow",
            "route": "/ws/vto/{request_id}",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWebSocketWorkflow",
            "request_id": request_id,
            "job_id": request_id,
            "connection_id": connection_id,
            "stage": "websocket",
            "websocket.event": event_name,
        },
    )
    apply_agentops_span_attributes(
        operation_name=event_name,
        extra={
            "operation": event_name,
            "request_id": request_id,
            "job_id": request_id,
            "connection_id": connection_id,
            "stage": "websocket",
            "route": "/ws/vto/{request_id}",
            "domain": "virtual_try_on",
            "message_preview": message_preview[:120] if message_preview else None,
        },
    )
    update_agentops_trace_tags(
        session_id=request_id,
        phase="VTO_WS",
        workflow="VirtualTryOnWebSocketWorkflow",
        extra_tags=["route:/ws/vto", "status:ok"],
        extra_metadata={
            "operation": event_name,
            "status": "ok",
            "route": "/ws/vto/{request_id}",
            "domain": "virtual_try_on",
            "workflow_name": "VirtualTryOnWebSocketWorkflow",
            "request_id": request_id,
            "job_id": request_id,
            "connection_id": connection_id,
            "stage": "websocket",
            "message_preview": message_preview[:120] if message_preview else None,
        },
    )


@router.websocket("/ws/vto/{request_id}")
async def websocket_vto_endpoint(websocket: WebSocket, request_id: str):
    await vto_ws_manager.connect(websocket, request_id)
    await _trace_websocket_event(
        request_id=request_id,
        event_name="ConnectVTOWebSocket",
    )
    try:
        # Keep the socket open. Trace each inbound message as a short job-level event.
        while True:
            data = await websocket.receive_text()
            if _is_vto_heartbeat_message(data):
                continue
            await _trace_websocket_event(
                request_id=request_id,
                event_name="ReceiveVTOWebSocketMessage",
                message_preview=data,
            )
    except WebSocketDisconnect:
        vto_ws_manager.disconnect(request_id)
        await _trace_websocket_event(
            request_id=request_id,
            event_name="DisconnectVTOWebSocket",
        )
