from google.adk.sessions import DatabaseSessionService
from app.core.config import settings

# ADK sẽ tự động xử lý pooling, create, get, update, delete session và persist state
session_service = DatabaseSessionService(db_url=settings.DATABASE_URL)