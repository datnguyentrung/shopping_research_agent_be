import asyncio
import json
import uuid

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sse_starlette import EventSourceResponse
from app.services.agent_ops.decorators import trace, agent, operation, tool

from app.core.artifacts import artifact_service
from app.core.security import get_current_user_optional
from app.agents.adk_orchestrator import shopping_orchestrator, create_orchestrator_agent
from app.core.llm_models import MODELS_TO_TRY
from app.agents.session_store import session_service
from app.schemas.ui_chunks import ChatRequest, ErrorChunk, DoneChunk
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_span_attributes, \
    update_agentops_trace_tags
from app.shopping_flow.phase_utils import search_and_prepare_stream
from app.utils.fallback_service import _is_retryable_error
from app.shopping_flow.ui_chunks import build_interactive_product_chunk
from app.shopping_flow.handlers.product_swipe import adk_product_swipe_node
from app.shopping_flow.progress_queue import bind_queue
from app.core.database import AsyncSessionLocal

# Import ADK
from google.adk.runners import Runner
from google.genai.types import Content, Part
import logging
# Khởi tạo logger
logger = logging.getLogger(__name__)
router = APIRouter()

@router.post("/chat")
async def stream_chat(
        request: Request,
        payload: ChatRequest,
        current_user: Optional[UUID] = Depends(get_current_user_optional),
) -> EventSourceResponse:
    logger.info(
        "[AUTH-DEBUG] current_user=%s has_auth_header=%s cookies=%s",
        current_user,
        bool(request.headers.get("authorization")),
        list(request.cookies.keys()),
    )

    # 🌟 THÊM LOG Ở ĐÂY 1: Kiểm tra xem Payload vào API có chính xác không
    logger.info(f"📥 [API IN] Nhận request: message='{payload.message}', sessionId='{payload.sessionId}'")

    async def _raw_event_generator():
        incoming_session_id = payload.sessionId
        trace_id = None
        is_new_session = False
        current_session = None

        # ==========================================
        # 1. XÁC ĐỊNH USER ID TỪ SỚM
        # ==========================================
        effective_user_id = str(current_user) if current_user else None

        if not effective_user_id and payload.hidden_events and isinstance(payload.hidden_events.payload, dict):
            uid_str = payload.hidden_events.payload.get("user_id") or payload.hidden_events.payload.get("userId")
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
            set_agentops_chat_context(
                session_id=trace_id,
                phase="INIT",
                chat_message=payload.message,
                hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                extra={
                    # "agentops.workflow": "ShoppingChatWorkflow",
                    "shopping.user_id": final_user_id,
                },
            )
            apply_agentops_span_attributes(operation_name="CreateNewSession")
            # Chủ động bắt ADK tạo khung Session mới trong DB luôn

            initial_state = {}
            if effective_user_id:
                initial_state["user_id"] = effective_user_id

            current_session = await session_service.create_session(
                session_id=trace_id,
                app_name="Shopping_Research_Agent",
                user_id=final_user_id,
                state=initial_state
            )

        state_dict = {}
        if current_session and current_session.state:
            state_dict = current_session.state if isinstance(current_session.state, dict) else {}

        set_agentops_chat_context(
            session_id=trace_id,
            phase=state_dict.get("phase", "INIT"),
            chat_message=payload.message,
            hidden_action=payload.hidden_events.action if payload.hidden_events else None,
            extra={
                # "agentops.workflow": "ShoppingChatWorkflow",
                "shopping.user_id": final_user_id,
            },
        )
        apply_agentops_span_attributes(operation_name="stream_chat")

        update_agentops_trace_tags(
            session_id=trace_id,
            phase=state_dict.get("phase", "INIT"),
            # workflow="ShoppingChatWorkflow",
            chat_message=payload.message,
            hidden_action=payload.hidden_events.action if payload.hidden_events else None,
            user_id=final_user_id,
            extra_tags=["route:/chat"],
            extra_metadata={
                "operation": "stream_chat",
                "is_new_session": is_new_session,
            },
        )

        should_fast_path = (
            payload.hidden_events
            and payload.hidden_events.action == "PRODUCT_FEEDBACK"
        ) or (
            state_dict.get("phase") in ("PRODUCT_SWIPE", "FINAL_SUMMARY")
            and payload.hidden_events
        )

        should_skip_questionnaire = (
                payload.hidden_events
                and payload.hidden_events.action in ("SKIP_SURVEY", "SKIP_QUESTIONNAIRE", "SKIP_CATEGORY")
        )

        if should_skip_questionnaire:
            logger.info("🚀 Kích hoạt Fast-Path cho Skip Questionnaire/Category, bypass LLM!")
            set_agentops_chat_context(
                session_id=trace_id,
                phase=state_dict.get("phase", "QUESTIONNAIRE"),
                chat_message=payload.message,
                hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                extra={
                    # "agentops.workflow": "ShoppingChatWorkflow",
                    "shopping.user_id": final_user_id,
                },
            )
            apply_agentops_span_attributes(operation_name="SkipQuestionnaireFastPath")

            try:
                state_dict = (
                    current_session.state
                    if isinstance(current_session.state, dict)
                    else current_session.state.to_dict()
                )
            except Exception:
                state_dict = {}

            keyword = (
                    state_dict.get("vi_keyword")
                    or state_dict.get("original_keyword")
                    or payload.message
                    or ""
            )

            yield {
                "data": json.dumps({
                    "type": "a2ui",
                    "a2ui": {
                        "type": "a2ui_processing_status",
                        "data": {
                            "statusText": "Đã bỏ qua câu hỏi, đang tìm sản phẩm phù hợp...",
                            "progressPercent": 45,
                        },
                    },
                }, ensure_ascii=False)
            }

            product_ids, products = await search_and_prepare_stream(
                final_search_keyword=keyword,
                user_message=keyword,
                answers=[],
                trace_id=trace_id,
                session_id=trace_id,
            )

            state_dict["raw_product_ids"] = product_ids
            state_dict["pending_product_ids"] = list(product_ids)
            state_dict["phase"] = "PRODUCT_SWIPE"
            state_dict["session_id"] = trace_id
            state_dict["user_id"] = final_user_id

            set_agentops_chat_context(
                session_id=trace_id,
                phase="PRODUCT_SWIPE",
                chat_message=payload.message,
                hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                extra={
                    # "agentops.workflow": "ShoppingChatWorkflow",
                    "shopping.user_id": final_user_id,
                },
            )

            update_agentops_trace_tags(
                session_id=trace_id,
                phase="PRODUCT_SWIPE",
                # workflow="ShoppingChatWorkflow",
                chat_message=payload.message,
                hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                user_id=final_user_id,
                extra_tags=["fast_path:skip_questionnaire"],
                extra_metadata={
                    "operation": "SkipQuestionnaireFastPath",
                },
            )

            apply_agentops_span_attributes(operation_name="SkipQuestionnaireFastPath")

            # Lưu state xuống DB
            async with AsyncSessionLocal() as db:
                await db.execute(
                    text(
                        "UPDATE sessions "
                        "SET state = CAST(:state AS jsonb), update_time = NOW() "
                        "WHERE id = :id"
                    ),
                    {
                        "state": json.dumps(state_dict, ensure_ascii=False),
                        "id": trace_id,
                    },
                )
                await db.commit()

            if not products:
                yield {
                    "data": json.dumps({
                        "type": "message",
                        "content": "Mình chưa tìm thấy sản phẩm phù hợp. Bạn thử mô tả cụ thể hơn một chút nhé.",
                    }, ensure_ascii=False)
                }
                yield {"data": DoneChunk().model_dump_json(exclude_none=True, by_alias=True)}
                yield {"data": "[DONE]"}
                return

            first_product = products[0]

            chunk_obj = build_interactive_product_chunk(first_product)
            yield {"data": chunk_obj.model_dump_json(exclude_none=True, by_alias=True)}

            yield {"data": DoneChunk().model_dump_json(exclude_none=True, by_alias=True)}
            yield {"data": "[DONE]"}
            return

        # ==========================================
        # FAST-PATH CHUYÊN DỤNG CHO PRODUCT SWIPE (BỎ QUA LLM)
        # ==========================================
        if should_fast_path:
            logger.info("🚀 Kích hoạt Fast-Path cho Product Swipe, bypass LLM!")
            set_agentops_chat_context(
                session_id=trace_id,
                phase="PRODUCT_SWIPE",
                chat_message=payload.message,
                hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                extra={
                    # "agentops.workflow": "ShoppingChatWorkflow",
                    "shopping.user_id": final_user_id,
                },
            )
            apply_agentops_span_attributes(operation_name="ProductSwipeFastPath")

            update_agentops_trace_tags(
                session_id=trace_id,
                phase="PRODUCT_SWIPE",
                # workflow="ShoppingChatWorkflow",
                chat_message=payload.message,
                hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                user_id=final_user_id,
                extra_tags=["fast_path:product_swipe"],
                extra_metadata={
                    "operation": "ProductSwipeFastPath",
                },
            )

            # [DEBUG] Log raw session state type & hidden_events
            logger.info(f"[SWIPE-DEBUG] current_session.state type={type(current_session.state)}, is_None={current_session.state is None}")
            logger.info(f"[SWIPE-DEBUG] hidden_events.action={payload.hidden_events.action}, payload type={type(payload.hidden_events.payload)}")
            logger.info(f"[SWIPE-DEBUG] hidden_events.payload={json.dumps(payload.hidden_events.payload, ensure_ascii=False, default=str)[:500] if payload.hidden_events.payload else 'None'}")

            # Lấy state hiện tại (Đảm bảo là dạng Dictionary)
            try:
                state_dict = current_session.state \
                    if isinstance(current_session.state, dict) else current_session.state.to_dict()
            except Exception as state_err:
                logger.error(f"[SWIPE-DEBUG] FAILED to convert state to dict: {state_err}", exc_info=True)
                state_dict = {}

            # [DEBUG] Log state_dict keys & pending_product_ids count
            state_keys = list(state_dict.keys()) if isinstance(state_dict, dict) else "NOT_A_DICT"
            pending_count = len(state_dict.get("pending_product_ids", [])) if isinstance(state_dict, dict) else "N/A"
            logger.info(f"[SWIPE-DEBUG] state_dict keys={state_keys}, pending_product_ids count={pending_count}")
            logger.info(f"[SWIPE-DEBUG] whitelist count={len(state_dict.get('whitelist', []))}, blacklist count={len(state_dict.get('blacklist', []))}")

            # Nhồi tín hiệu vào cho node xử lý
            state_dict["hidden_action"] = payload.hidden_events.action
            state_dict["hidden_payload"] = payload.hidden_events.payload
            state_dict["session_id"] = trace_id
            state_dict["user_id"] = final_user_id

            try:
                # Chạy thẳng logic hardcode cực nhanh của bạn
                chunk_count = 0
                logger.info("[SWIPE-DEBUG] Bắt đầu iterate adk_product_swipe_node...")

                # BẮN THẲNG SQL: Ép DB lưu giỏ hàng trong 1 nốt nhạc, không dùng ADK Event
                async def _save_state_bg(state_to_save, s_id):
                    try:
                        async with AsyncSessionLocal() as db:
                            await db.execute(
                                text(
                                    "UPDATE sessions SET state = CAST(:state AS jsonb), update_time = NOW() WHERE id = :id"),
                                {
                                    "state": json.dumps(state_to_save, ensure_ascii=False),
                                    "id": s_id
                                }
                            )
                            await db.commit()
                        logger.info("[SWIPE-DEBUG] State saved to DB successfully")
                    except Exception as db_err:
                        logger.error(f"Lỗi lưu State bằng Raw SQL: {db_err}", exc_info=True)

                async for chunk in adk_product_swipe_node(state_dict):
                    chunk_count += 1
                    chunk_type = type(chunk).__name__
                    chunk_repr = str(chunk)[:200]
                    logger.info(f"[SWIPE-DEBUG] chunk #{chunk_count}: type={chunk_type}, repr={chunk_repr}")

                    if isinstance(chunk, dict) and "state_update" in chunk:
                        # Persist state delta via ADK append_event
                        state_update = chunk["state_update"]
                        current_session.state = state_update
                        set_agentops_chat_context(
                            session_id=trace_id,
                            phase=state_update.get("phase", state_dict.get("phase", "PRODUCT_SWIPE")),
                            chat_message=payload.message,
                            hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                            extra={
                                # "agentops.workflow": "ShoppingChatWorkflow",
                                "shopping.user_id": final_user_id,
                            },
                        )
                        apply_agentops_span_attributes(operation_name="ProductSwipeFastPath")

                        update_agentops_trace_tags(
                            session_id=trace_id,
                            phase=state_update.get("phase", state_dict.get("phase", "PRODUCT_SWIPE")),
                            # workflow="ShoppingChatWorkflow",
                            chat_message=payload.message,
                            hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                            user_id=final_user_id,
                            extra_tags=["state:update"],
                            extra_metadata={
                                "operation": "ProductSwipeStateUpdate",
                                "whitelist_count": len(state_update.get("whitelist", [])),
                                "blacklist_count": len(state_update.get("blacklist", [])),
                                "pending_count": len(state_update.get("pending_product_ids", [])),
                            },
                        )

                        # Non-blocking: DB save chạy ngầm, không chặn SSE stream
                        save_task = asyncio.create_task(_save_state_bg(state_update, trace_id))

                        continue

                    if hasattr(chunk, "model_dump_json"):
                        yield {"data": chunk.model_dump_json(exclude_none=True, by_alias=True)}
                    else:
                        yield {"data": json.dumps(chunk, ensure_ascii=False)}

                logger.info(f"[SWIPE-DEBUG] Generator finished. Total chunks={chunk_count}")
                # Đóng luồng ngay lập tức
                yield {"data": DoneChunk().model_dump_json(exclude_none=True, by_alias=True)}
                yield {"data": "[DONE]"}
                return  # THOÁT HẲN, KHÔNG CHẠY XUỐNG RUNNER NỮA!

            except Exception as e:
                logger.error(f"Lỗi Fast-Path: {e}", exc_info=True)
                yield {"data": ErrorChunk(error=str(e)).model_dump_json()}
                yield {"data": "[DONE]"}
                return

        # ==========================================
        # 4. KÍCH HOẠT LUỒNG CHAT ADK VỚI FALLBACK MODEL
        # ==========================================
        try:
            if is_new_session:
                yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_session_init", "data": {"sessionId": trace_id}}})}

            @operation(name="RunShoppingOrchestrator")
            async def _run_with_fallback():
                """Chạy Runner với fallback qua MODELS_TO_TRY."""
                nonlocal current_runner
                last_error = None

                for model in MODELS_TO_TRY:
                    try:
                        set_agentops_chat_context(
                            session_id=trace_id,
                            phase=state_dict.get("phase", "INIT"),
                            chat_message=payload.message,
                            hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                            model=model,
                            extra={
                                # "agentops.workflow": "ShoppingChatWorkflow",
                                "shopping.user_id": final_user_id,
                            },
                        )
                        apply_agentops_span_attributes(operation_name="RunShoppingOrchestrator")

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
                # --- 4.1 CHẠY RUNNER SONG SONG VỚI PROGRESS QUEUE ---
                progress_queue = asyncio.Queue()
                bind_queue(progress_queue)

                runner_error = None

                @operation(name="StreamOrchestratorEvents")
                async def _run_runner():
                    """Task ngầm: chạy ADK runner, đẩy mọi event vào queue."""
                    nonlocal runner_error
                    try:
                        apply_agentops_span_attributes(operation_name="StreamOrchestratorEvents")
                        async for event in _run_with_fallback():
                            await progress_queue.put(event)
                    except Exception as e:
                        runner_error = e
                    finally:
                        await progress_queue.put(None)  # sentinel: runner done

                asyncio.create_task(_run_runner())

                # Task chính: lắng nghe queue, yield về FE ngay lập tức
                while True:
                    item = await progress_queue.get()
                    if item is None:
                        break

                    # ── Progress chunk từ handlers ──
                    if isinstance(item, dict) and item.get("type") == "progress":
                        yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_processing_status", "data": item}})}
                        continue

                    # ── Dict event (product dict, etc.) ──
                    if isinstance(item, dict):
                        if "product_id" in item or "productId" in item:
                            yield {"data": json.dumps({"type": "a2ui", "a2ui": {"type": "a2ui_single_product_received", "data": {"product": item}}})}
                        else:
                            yield {"data": json.dumps(item)}
                        continue

                    # ── String event (model text) ──
                    if isinstance(item, str) and item.strip():
                        yield {"data": json.dumps({"type": "message", "content": item.strip(), "sessionId": trace_id})}
                        continue

                    # ── ADK Event object ──
                    ai_text = ""
                    if hasattr(item, "message") and item.message:
                        if hasattr(item.message, "parts") and item.message.parts:
                            for part in item.message.parts:
                                if hasattr(part, "text") and isinstance(part.text, str):
                                    ai_text += part.text + "\n"
                    if not ai_text:
                        if hasattr(item, "text") and isinstance(item.text, str):
                            ai_text = item.text
                        elif hasattr(item, "content") and isinstance(item.content, str):
                            ai_text = item.content

                    ai_text = ai_text.strip()
                    if ai_text:
                        yield {"data": json.dumps({"type": "message", "content": ai_text})}

                if runner_error:
                    raise runner_error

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
                    if hasattr(updated_session, "state") and updated_session.state:
                        updated_state = (
                            updated_session.state
                            if isinstance(updated_session.state, dict)
                            else updated_session.state.to_dict()
                        )
                        set_agentops_chat_context(
                            session_id=trace_id,
                            phase=updated_state.get("phase", state_dict.get("phase", "INIT")),
                            chat_message=payload.message,
                            hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                            extra={
                                # "agentops.workflow": "ShoppingChatWorkflow",
                                "shopping.user_id": final_user_id,
                            },
                        )
                        apply_agentops_span_attributes(operation_name="AfterRunnerUIScan")

                        update_agentops_trace_tags(
                            session_id=trace_id,
                            phase=updated_state.get("phase", state_dict.get("phase", "INIT")),
                            # workflow="ShoppingChatWorkflow",
                            chat_message=payload.message,
                            hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                            user_id=final_user_id,
                            extra_tags=["runner:ui_scan"],
                            extra_metadata={
                                "operation": "AfterRunnerUIScan",
                            },
                        )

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
                            if "statusText" in obj and "progressPercent" in obj:
                                chunks.append({
                                    "type": "a2ui_processing_status",
                                    "data": {
                                        "statusText": obj["statusText"],
                                        "progressPercent": obj.get("progressPercent", 0),
                                    },
                                })
                            if obj.get("type") == "a2ui_done" or (not any(k in obj for k in ["next_question", "products", "statusText"])):
                                # Neu dict trong hoac co type = a2ui_done
                                pass

                            # ✅ THÊM: Nhận diện message content
                            if "content" in obj and isinstance(obj.get("content"), str) and "type" in obj:
                                chunks.append({"type": "message", "data": obj})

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

                            # ✅ Message chunks: gửi trực tiếp, KHÔNG bọc a2ui
                            if chunk["type"] == "message":
                                yield {"data": json.dumps({
                                    "type": "message",
                                    "content": chunk["data"].get("content", ""),
                                })}
                            # ✅ Các chunk khác: gói thành a2ui như cũ
                            else:
                                yield {"data": json.dumps({"type": "a2ui", "a2ui": chunk})}

                        if chunk["type"] == "a2ui_interactive_product":
                            has_product_in_chunks = True

                    # ── TRẠM 4: Fallback pending_product_ids ──
                    if not has_product_in_chunks and hasattr(updated_session, "state") and updated_session.state:
                        state_dict = updated_session.state if isinstance(updated_session.state, dict) else updated_session.state.to_dict()
                        pending_ids = state_dict.get("pending_product_ids", [])
                        if pending_ids and len(pending_ids) > 0:
                            _first_pid = pending_ids[0]
                            logger.info(
                                "[UI-SCAN] FALLBACK → pending_product_ids (reason: has_product=%s, ui_found_len=%d). Yielding product id=%s",
                                has_product_in_chunks, len(ui_found), _first_pid,
                            )

                            # Lấy chi tiết từ Redis cache
                            from app.services import redis_service
                            _prod = await redis_service.get_cached_product(trace_id, _first_pid)
                            if _prod:
                                chunk_obj = build_interactive_product_chunk(_prod)
                                yield {"data": chunk_obj.model_dump_json(exclude_none=True, by_alias=True)}
                            else:
                                logger.warning("[UI-SCAN] FALLBACK: product %s not found in Redis cache", _first_pid)
                        else:
                            logger.debug("[UI-SCAN] FALLBACK branch entered but pending_product_ids is empty (has_product=%s, ui_found_len=%s)", has_product_in_chunks, len(ui_found))

                yield {"data": DoneChunk().model_dump_json(exclude_none=True, by_alias=True)}
                yield {"data": "[DONE]"}
                logger.info("[DEBUG] Event generator completed successfully for session %s", trace_id)

            except asyncio.TimeoutError:
                yield {"data": json.dumps({"type": "error", "content": "Timeout sau 30s"})}

        except Exception as exc:
            import traceback
            traceback.print_exc()

            try:
                update_agentops_trace_tags(
                    session_id=locals().get("trace_id"),
                    phase="ERROR",
                    # workflow="ShoppingChatWorkflow",
                    chat_message=payload.message,
                    hidden_action=payload.hidden_events.action if payload.hidden_events else None,
                    user_id=locals().get("final_user_id"),
                    extra_tags=["status:error"],
                    extra_metadata={
                        "error": str(exc),
                    },
                )
            except Exception:
                pass

            yield {"data": ErrorChunk(error=str(exc)).model_dump_json()}
            yield {"data": "[DONE]"}

    @trace(
        name="ShoppingChatWorkflow",
        tags=["shopping_chat"],
    )
    async def _run_traced_workflow(output_queue: asyncio.Queue):
        try:
            async for event in _raw_event_generator():
                await output_queue.put(event)

        except Exception as e:
            logger.error("[TRACE-WORKFLOW] ShoppingChatWorkflow failed: %s", e, exc_info=True)
            await output_queue.put({
                "data": ErrorChunk(error=str(e)).model_dump_json(exclude_none=True, by_alias=True)
            })
            await output_queue.put({"data": "[DONE]"})

        finally:
            await output_queue.put(None)

    async def _event_generator():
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
    final_user_id = str(current_user) if current_user else "guest"

    session = await session_service.get_session(
        app_name="Shopping_Research_Agent",
        session_id=session_id,
        user_id=final_user_id
    )

    history = []
    if session and hasattr(session, "state") and session.state:
        state_dict = session.state if isinstance(session.state, dict) else session.state.to_dict()

        # Lấy trực tiếp mảng chat_history mà bạn đã cất công lưu trong logic Swipe
        history = state_dict.get("chat_history", [])

    return {
        "sessionId": session_id,
        "history": history
    }

