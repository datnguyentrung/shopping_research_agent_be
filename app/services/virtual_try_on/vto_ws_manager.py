from fastapi import WebSocket, WebSocketDisconnect

from app.services.agent_ops.chat_context import apply_agentops_span_attributes
from app.services.agent_ops.decorators import operation

# Tương đương với ClassSessionWebSocketHandler
class VTOConnectionManager:
    def __init__(self):
        # Lưu trữ các kết nối đang active theo request_id
        self.active_connections: dict[str, WebSocket] = {}

    async def connect(self, websocket: WebSocket, request_id: str):
        # Chấp nhận kết nối từ Frontend
        await websocket.accept()
        self.active_connections[request_id] = websocket
        print(f"🔌 Frontend đã kết nối lắng nghe request: {request_id}")

    def disconnect(self, request_id: str):
        # Xóa kết nối khi Frontend đóng hoặc mất mạng
        if request_id in self.active_connections:
            del self.active_connections[request_id]
            print(f"❌ Đã ngắt kết nối request: {request_id}")

    @operation(name="SendVTOWebSocketResult")
    async def send_vto_result(self, request_id: str, data: dict):
        apply_agentops_span_attributes(
            operation_name="SendVTOWebSocketResult",
            extra={
                "operation": "SendVTOWebSocketResult",
                "request_id": request_id,
                "job_id": request_id,
                "connection_id": f"ws_{request_id}",
                "stage": "websocket",
                "route": "/ws/vto/{request_id}",
                "domain": "virtual_try_on",
                "websocket.has_active_connection": request_id in self.active_connections,
                "websocket.result_status": data.get("status") if isinstance(data, dict) else None,
            },
        )
        # Bắn dữ liệu thẳng về Frontend nếu họ đang online
        if request_id in self.active_connections:
            websocket = self.active_connections[request_id]
            await websocket.send_json(data)

# Khởi tạo một instance dùng chung (Singleton)
vto_ws_manager = VTOConnectionManager()