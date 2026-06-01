import asyncio
import copy
import json
from typing import Optional
from uuid import UUID

from app.memory.adk_state import ShoppingState
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.services import redis_service
from app.core.database import SessionLocal
from app.utils.time_to_live_utils import random_one_day, random_one_week


def _backup_state_to_db_sync(session_id: str, state: ShoppingState, user_id: str = None):
    effective_user_id = user_id or state.get("user_id")
    if not effective_user_id:
        return

    effective_user_id = str(effective_user_id)

    db = SessionLocal()
    try:
        conversation_repo = ConversationRepository(db)
        message_repo = MessageRepository(db)

        state_to_save = copy.deepcopy(state)
        chat_history = state_to_save.pop("chat_history", [])
        state_to_save.pop("user_id", None)

        state_to_save = json.loads(
            json.dumps(state_to_save, default=str, ensure_ascii=False)
        )

        keyword = state_to_save.get("vi_keyword") or state_to_save.get("original_keyword")
        conversation_title = f"Tìm kiếm: {keyword}" if keyword else "Cuộc hội thoại mua sắm"

        conversation_repo.upsert_conversation(
            session_id=session_id,
            state_blob=state_to_save,
            user_id=effective_user_id,
            title=conversation_title,
        )
        message_repo.sync_messages(session_id, chat_history)
    except Exception as e:
        print(f"[❌ LỖI DB] Không thể backup session {session_id}: {e}")
        db.rollback()
    finally:
        db.close()


async def get_or_create_state(session_id: str, user_id: Optional[UUID] = None) -> ShoppingState:
    redis_key = f"shopping_state:{session_id}"
    state = await redis_service.get_state(redis_key)

    if state:
        if user_id:
            old_user_id = state.get("user_id")
            # Luôn update user_id trong state
            state["user_id"] = user_id
            # Chỉ save lại nếu user_id thực sự thay đổi (guest → user)
            if old_user_id != user_id:
                await save_state(session_id, state)
        return state

    # Cache miss: thử khôi phục từ DB
    if user_id:
        db = SessionLocal()
        try:
            conversation_repo = ConversationRepository(db)
            message_repo = MessageRepository(db)
            saved_state = conversation_repo.get_conversation_state(session_id)

            if saved_state:
                db_messages = message_repo.get_messages_by_conversation(session_id)
                chat_history = [
                    {"role": msg.sender, "content": msg.content}
                    for msg in db_messages
                ]
                saved_state["chat_history"] = chat_history
                saved_state["user_id"] = user_id
                await save_state(session_id, saved_state)
                return saved_state
        except Exception as e:
            print(f"[❌ LỖI KHÔI PHỤC DB] {e}")
        finally:
            db.close()

    # Tạo state mới
    initial_state: ShoppingState = {
        "session_id": session_id,
        "user_id": user_id,  # string hoặc None
        "phase": "INIT",
        "original_keyword": "",
        "vi_keyword": "",
        "current_message": "",
        "hidden_action": None,
        "hidden_payload": None,
        "category_map": {},
        "current_category_id": "",
        "leaf_category_name": "",
        "attributes": [],
        "current_attribute_id": 0,
        "answers": [],
        "raw_products": [],
        "pending_products": [],
        "whitelist": [],
        "blacklist": [],
        "preferred_keywords": [],
        "chat_history": [],
    }
    await save_state(session_id, initial_state)
    return initial_state


async def save_state(session_id: str, state: ShoppingState):
    redis_key = f"shopping_state:{session_id}"
    ttl = random_one_day() if state.get("user_id") else random_one_week()

    await redis_service.set_state(redis_key, state, ttl)

    user_id = state.get("user_id")
    asyncio.create_task(
        asyncio.to_thread(_backup_state_to_db_sync, session_id, state, user_id)
    )


async def clear_state(session_id: str):
    redis_key = f"shopping_state:{session_id}"
    await redis_service.delete_key(redis_key)