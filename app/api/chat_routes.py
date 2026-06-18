import asyncio
import json
import uuid

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends
from sse_starlette import EventSourceResponse

from app.core.artifacts import artifact_service
from app.core.security import get_current_user_optional
from app.agents.adk_orchestrator import shopping_orchestrator, create_orchestrator_agent
from app.core.llm_models import MODELS_TO_TRY
from app.memory.session_store import session_service
from app.models.ui_chunks import ChatRequest, ErrorChunk, DoneChunk
from app.utils.fallback_service import _is_retryable_error

# Import ADK
from google.adk.runners import Runner
from google.genai.types import Content, Part
import logging
# Khởi tạo logger
logger = logging.getLogger(__name__)
router = APIRouter()

@router.post("/chat")
async def stream_chat(
        payload: ChatRequest,
        current_user: Optional[UUID] = Depends(get_current_user_optional),
) -> EventSourceResponse:
    # 🌟 THÊM LOG Ở ĐÂY 1: Kiểm tra xem Payload vào API có chính xác không
    logger.info(f"📥 [API IN] Nhận request: message='{payload.message}', sessionId='{payload.sessionId}'")

    async def _event_generator():
        incoming_session_id = payload.sessionId
        trace_id = None
        is_new_session = False
        current_session = None

        # ==========================================
        # 1. XÁC ĐỊNH USER ID TỪ SỚM
        # ==========================================
        effective_user_id = str(current_user) if current_user else None

        if not effective_user_id and payload.hidden_events and isinstance(payload.hidden_events.payload, dict):
            uid_str = payload.hidden_events.payload.get("userId") or payload.hidden_events.payload.get("user_id")
            if uid_str:
                effective_user_id = uid_str

        final_user_id = effective_user_id or "guest"

        # ==========================================
        # 2. TÌM HOẶC TẠO SESSION (Bù đắp get_or_create_state cũ)
        # ==========================================
        # ==========================================
        if incoming_session_id:
            try:
                # 🌟 THÊM LOG Ở ĐÂY 2: Bắt đầu tìm kiếm
                logger.info(f"🔍 Đang truy vấn DB để lấy session: {incoming_session_id}")
                current_session = await session_service.get_session(
                    app_name="Shopping_Research_Agent",
                    session_id=incoming_session_id,
                    user_id=final_user_id
                )

                if current_session:
                    logger.info("✅ Đã tìm thấy session cũ trong DB!")
                    trace_id = incoming_session_id
                else:
                    logger.warning("⚠️ LẠ LÙNG: Database trả về None cho session này!")
            except Exception as e:
                # 🌟 THAY CHỮ "pass" BẰNG LOG LỖI ĐỂ TÓM GỌN BUG
                logger.error(f"❌ DB CRASH khi lấy session {incoming_session_id}: {str(e)}", exc_info=True)


        if not trace_id:
            trace_id = str(uuid.uuid4())
            is_new_session = True
            logger.info(f"Creating new session with trace_id: {trace_id} for user: {current_user}")
            # Chủ động bắt ADK tạo khung Session mới trong DB luôn

            initial_state = {}
            if effective_user_id:
                initial_state["userId"] = effective_user_id

            current_session = await session_service.create_session(
                session_id=trace_id,
                app_name="Shopping_Research_Agent",
                user_id=final_user_id,
                state=initial_state
            )

        # ==========================================
        # 4. KÍCH HOẠT LUỒNG CHAT ADK VỚI FALLBACK MODEL
        # ==========================================
        try:
            if is_new_session:
                yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_session_init", "data": {"sessionId": trace_id}}})}

            async def _run_with_fallback():
                """Chạy Runner với fallback qua MODELS_TO_TRY."""
                nonlocal current_runner
                last_error = None

                for model in MODELS_TO_TRY:
                    try:
                        if model != MODELS_TO_TRY[0]:
                            logger.info(f"[Fallback] Orchestrator chuyển sang model '{model}'...")
                            current_runner = Runner(
                                app_name="Shopping_Research_Agent",
                                agent=create_orchestrator_agent(model),
                                session_service=session_service,
                                artifact_service=artifact_service,
                            )

                        # Nếu message rỗng nhưng có hidden_events → nhét dữ liệu vào
                        # để model ADK biết user vừa bấm/chọn gì
                        user_text = payload.message or ""
                        if not user_text.strip() and payload.hidden_events:
                            he = payload.hidden_events
                            user_text = f"[Hành động người dùng] action={he.action}, data={he.payload}"

                        async for event in current_runner.run_async(
                                user_id=final_user_id,
                                session_id=trace_id,
                                new_message=Content(parts=[Part(text=user_text)])
                        ):
                            yield event
                        return  # thành công -> thoát

                    except Exception as e:
                        last_error = e
                        error_msg = str(e)
                        logger.warning(f"[Fallback] Orchestrator model '{model}' thất bại: {error_msg}")

                        if _is_retryable_error(e):
                            logger.info(f"[Fallback] Lỗi retryable '{model}'. Chuyển sang model tiếp theo...")
                            continue

                        # Lỗi nghiêm trọng -> raise ngay
                        raise e

                raise RuntimeError(
                    f"Tất cả {len(MODELS_TO_TRY)} model đều thất bại cho Orchestrator. Lỗi cuối: {last_error}"
                )

            current_runner = Runner(
                app_name="Shopping_Research_Agent",
                agent=shopping_orchestrator,
                session_service=session_service,
                artifact_service=artifact_service,
            )

            try:
                # --- 4.1 BẮT TEXT VÀ THANH TIẾN TRÌNH ---
                logger.info("[DEBUG] Starting to iterate runner events...")
                async for event in _run_with_fallback():
                    logger.info("[DEBUG] Received event from runner: type=%s, content=%s", type(event).__name__, str(event)[:200])
                    if isinstance(event, dict):
                        if "productId" in event or "product_id" in event:
                            yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_single_product_received", "data": {"product": event}}})}
                        else:
                            yield {"data": json.dumps(event)}
                        continue
                    elif isinstance(event, str) and event.strip():
                        yield {"data": json.dumps({"type": "message", "content": event.strip(), "sessionId": trace_id})}
                        continue

                    ai_text = ""
                    if hasattr(event, "message") and event.message:
                        if hasattr(event.message, "parts") and event.message.parts:
                            for part in event.message.parts:
                                if hasattr(part, "text") and isinstance(part.text, str):
                                    ai_text += part.text + "\n"
                    if not ai_text:
                        if hasattr(event, "text") and isinstance(event.text, str):
                            ai_text = event.text
                        elif hasattr(event, "content") and isinstance(event.content, str):
                            ai_text = event.content

                    ai_text = ai_text.strip()
                    if ai_text:
                        yield {"data": json.dumps({"type": "message", "content": ai_text, "sessionId": trace_id})}

                    tool_calls = []
                    if hasattr(event, "actions") and getattr(event.actions, "tool_calls", None):
                        tool_calls = event.actions.tool_calls
                    for tc in tool_calls:
                        tool_name = tc.get("name", "") if isinstance(tc, dict) else getattr(tc, "name", "")
                        if tool_name == "analyze_and_categorize_request":
                            yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_processing_status", "data": {"statusText": "🔍 Đang phân tích yêu cầu...", "progressPercent": 15}}})}
                        elif tool_name == "search_and_rank_products":
                            yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_processing_status", "data": {"statusText": "🛒 Đang quét kho hàng...", "progressPercent": 60}}})}
                        elif tool_name == "category_drilldown_handler":
                            yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_processing_status", "data": {"statusText": "📂 Đang phân loại danh mục...", "progressPercent": 30}}})}
                        elif tool_name == "questionnaire_handler":
                            yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_processing_status", "data": {"statusText": "📝 Đang xử lý câu trả lời...", "progressPercent": 45}}})}

                logger.info("[DEBUG] Runner event loop finished. Fetching updated session from DB...")
                # --- 4.2 KỸ THUẬT "ĐI CỬA SAU": LỤC LẠI DATABASE TÌM NÚT BẤM ---
                updated_session = await session_service.get_session(
                    app_name="Shopping_Research_Agent",
                    user_id=final_user_id,
                    session_id=trace_id
                )

                # ── TRẠM 1: Log kết quả get_session ──
                if updated_session is None:
                    logger.warning("[UI-SCAN] get_session returned None — no session to scan for UI chunks.")
                else:
                    _events = getattr(updated_session, "events", None)
                    logger.info(
                        "[UI-SCAN] updated_session type=%s, events type=%s, events count=%s",
                        type(updated_session).__name__,
                        type(_events).__name__,
                        len(_events) if _events is not None else "N/A",
                    )

                if updated_session and hasattr(updated_session, "events"):
                    def find_ui_chunks(obj):
                        chunks = []
                        if isinstance(obj, dict):
                            if "next_question" in obj and isinstance(obj["next_question"], dict):
                                chunks.append({"type": "a2ui_questionnaire", "data": obj["next_question"]})
                            if "first_attribute" in obj and isinstance(obj["first_attribute"], dict):
                                chunks.append({"type": "a2ui_questionnaire", "data": obj["first_attribute"]})
                            if "next_attribute" in obj and isinstance(obj["next_attribute"], dict):
                                chunks.append({"type": "a2ui_questionnaire", "data": obj["next_attribute"]})
                            if "all_attributes" in obj and isinstance(obj["all_attributes"], list):
                                chunks.append({
                                    "type": "a2ui_questionnaire_batch",
                                    "data": {
                                        "questions": obj["all_attributes"]
                                    }
                                })
                            if "child_options" in obj and isinstance(obj["child_options"], list):
                                chunks.append({
                                    "type": "a2ui_questionnaire",
                                    "data": {
                                        "id": "cat_root",
                                        "name": "Chi tiết hơn, bạn muốn tìm loại nào?",
                                        "options": obj["child_options"]
                                    }
                                })
                            if "products" in obj and isinstance(obj["products"], list) and len(obj["products"]) > 0:
                                chunks.append({
                                    "type": "a2ui_interactive_product",
                                    "data": {
                                        "product": obj["products"][0],
                                        "reasonsToReject": ["Giá", "Phong cách", "Thương hiệu", "Tính năng", "Lý do khác..."]
                                    }
                                })

                            for v in obj.values():
                                chunks.extend(find_ui_chunks(v))
                        elif isinstance(obj, list):
                            for item in obj:
                                chunks.extend(find_ui_chunks(item))
                        return chunks

                    # Quét ngược 5 sự kiện gần nhất trong Database để tìm cái Form mới nhất
                    ui_found = []
                    _reversed_events = list(reversed(updated_session.events))[:5]
                    logger.debug("[UI-SCAN] Scanning last %d events (total events=%d)", len(_reversed_events), len(updated_session.events))

                    for idx, ev in enumerate(_reversed_events):
                        logger.debug("[UI-SCAN] Event #%d (from end): type=%s, has model_dump=%s", idx, type(ev).__name__, hasattr(ev, "model_dump"))
                        if hasattr(ev, "model_dump"):
                            try:
                                ev_dict = ev.model_dump(exclude_none=True)
                                chunks = find_ui_chunks(ev_dict)
                                logger.debug("[UI-SCAN] Event #%d find_ui_chunks returned %d chunk(s): %s", idx, len(chunks), [c["type"] for c in chunks])
                                if chunks:
                                    ui_found.extend(chunks)
                                    break
                            except Exception as parse_err:
                                logger.debug("[UI-SCAN] Event #%d model_dump or parse failed: %s", idx, parse_err)

                    # ── TRẠM 3: Log ui_found trước khi render ──
                    logger.info(
                        "[UI-SCAN] ui_found total=%d, types=[%s]",
                        len(ui_found),
                        ", ".join(c["type"] for c in ui_found),
                    )

                    # Loại bỏ trùng lặp và gửi thẳng về cho Frontend
                    seen_ids = set()
                    has_product_in_chunks = False

                    for chunk in ui_found:
                        chunk_id = chunk["data"].get("id", str(chunk["data"]))
                        if chunk_id not in seen_ids:
                            seen_ids.add(chunk_id)
                            yield {"data": json.dumps({"type": "a2ui", "a2ui": chunk})}

                        if chunk["type"] == "a2ui_interactive_product":
                            has_product_in_chunks = True

                    # ── TRẠM 4: Fallback pending_products ──
                    if not has_product_in_chunks and hasattr(updated_session, "state") and updated_session.state:
                        state_dict = updated_session.state if isinstance(updated_session.state, dict) else updated_session.state.to_dict()
                        pending = state_dict.get("pending_products", [])
                        if pending and len(pending) > 0:
                            _prod = pending[0]
                            _prod_id = getattr(_prod, "product_id", None) or getattr(_prod, "productId", None) or (str(_prod)[:80] if _prod else "?")
                            logger.info(
                                "[UI-SCAN] FALLBACK → pending_products (reason: has_product=%s, ui_found_len=%d). Yielding product id=%s",
                                has_product_in_chunks, len(ui_found), _prod_id,
                            )
                            yield {"data": json.dumps({
                                "type": "a2ui",
                                "a2ui": {
                                    "type": "a2ui_interactive_product",
                                    "data": {
                                        "product": _prod,
                                        "reasonsToReject": ["Giá", "Phong cách", "Thương hiệu", "Tính năng",
                                                            "Lý do khác..."]
                                    }
                                }
                            }, ensure_ascii=False)}
                        else:
                            logger.debug("[UI-SCAN] FALLBACK branch entered but pending_products is empty (has_product=%s, ui_found_len=%s)", has_product_in_chunks, len(ui_found))

                yield {"data": DoneChunk().model_dump_json(exclude_none=True, by_alias=True)}
                yield {"data": "[DONE]"}
                logger.info("[DEBUG] Event generator completed successfully for session %s", trace_id)

            except asyncio.TimeoutError:
                yield {"data": json.dumps({"type": "error", "content": "Timeout sau 30s"})}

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
    session = await session_service.get_session(
        app_name="Shopping_Research_Agent",
        session_id=session_id,
        user_id=current_user
    )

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