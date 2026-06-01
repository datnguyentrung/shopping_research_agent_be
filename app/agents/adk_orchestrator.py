import uuid
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from app.memory.session_store import get_or_create_state, save_state
from app.models.ui_chunks import ChatRequest, MessageChunk, A2UIChunk

# Import các Nodes của bạn
from app.core.shopping_flow.handlers.initial import adk_initial_node
from app.core.shopping_flow.handlers.category_drilldown import adk_category_drilldown_node
from app.core.shopping_flow.handlers.questionnaire import adk_questionnaire_node
from app.core.shopping_flow.handlers.product_swipe import adk_product_swipe_node
from app.services.lite_llm.intent_analyzer_service import analyze_user_intent


async def run_shopping_orchestrator(payload: ChatRequest, user_id: Optional[UUID] = None):
    session_id = getattr(payload, "sessionId", None)
    is_new_session = False

    if not session_id:
        session_id = str(uuid.uuid4())
        is_new_session = True

    effective_user_id = user_id
    if not effective_user_id and payload.hidden_events and isinstance(payload.hidden_events.payload, dict):
        # Thử tìm userId trong hidden_events.payload
        uid_str = payload.hidden_events.payload.get("userId") or payload.hidden_events.payload.get("user_id")
        if uid_str:
            try:
                effective_user_id = UUID(uid_str)
            except:
                pass

    # get_or_create_state đã xử lý user_id bên trong
    state = await get_or_create_state(session_id, user_id)

    # Ép kiểu user_id vào state để các Handler sử dụng
    state["user_id"] = str(effective_user_id) if effective_user_id else None

    state["current_message"] = (payload.message or "").strip()
    state["hidden_action"] = payload.hidden_events.action if payload.hidden_events else None
    state["hidden_payload"] = payload.hidden_events.payload if payload.hidden_events else None

    keyword = state.get("vi_keyword") or state.get("original_keyword")
    conversation_title = f"Tìm kiếm: {keyword}" if keyword else "Cuộc hội thoại mua sắm"

    if is_new_session:
        yield A2UIChunk(a2ui={"type": "a2ui_session_init",
                              "data": {
                                  "sessionId": session_id,
                                  "title": conversation_title,
                                  "createdAt": datetime.now(timezone.utc).isoformat(),
                              }})

    current_phase = state.get("phase", "INIT")
    node_runner = None

    if state["hidden_action"]:
        if state["hidden_action"] == "PRODUCT_FEEDBACK" or current_phase == "PRODUCT_SWIPE":
            node_runner = adk_product_swipe_node(state)
        elif state["hidden_action"] in ["SUBMIT_SURVEY", "SKIP_SURVEY"]:
            if current_phase == "CATEGORY_DRILLDOWN":
                node_runner = adk_category_drilldown_node(state)
            elif current_phase == "QUESTIONNAIRE":
                node_runner = adk_questionnaire_node(state)

    elif state["current_message"]:
        yield A2UIChunk(a2ui={"type": "a2ui_processing_status",
                              "data": {"statusText": "🧠 Đang phân tích yêu cầu của bạn...", "progressPercent": 1}})

        intent_data = await analyze_user_intent(state["current_message"])

        if intent_data.get("intent") == "start_new_search":
            clean_keyword = intent_data.get("keyword") or state["current_message"]
            state["original_keyword"] = clean_keyword
            state["current_message"] = clean_keyword
            state["phase"] = "INIT"
            node_runner = adk_initial_node(state)
        else:
            reply = intent_data.get("reply_text", "Chào bạn! Mình có thể giúp gì cho bạn hôm nay?")
            yield MessageChunk(content=reply)
            await save_state(session_id, state)
            return
    else:
        yield MessageChunk(content="Mình chưa nhận được thông tin, bạn hãy thử lại nhé.")
        return

    if node_runner:
        async for output in node_runner:
            if isinstance(output, dict) and "state_update" in output:
                updated = output["state_update"]

                # Bảo vệ user_id không bị node ghi đè
                preserved_user_id = state.get("user_id")
                state.update(updated)
                if preserved_user_id and not state.get("user_id"):
                    state["user_id"] = preserved_user_id

                await save_state(session_id, state)
            else:
                yield output