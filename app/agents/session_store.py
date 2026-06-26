from google.adk.sessions import DatabaseSessionService
from sqlalchemy.engine import URL
from app.core.config import settings

DB_HOST = settings.DB_HOST
DB_PORT = settings.DB_PORT
DB_NAME = settings.DB_NAME
DB_USER = settings.DB_USER
DB_PASSWORD = settings.DB_PASSWORD

ADK_ASYNC_URL = URL.create(
    drivername="postgresql+asyncpg",
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=DB_PORT,
    database=DB_NAME,
    query={"ssl": "require"},
)

session_service = DatabaseSessionService(db_url=ADK_ASYNC_URL.render_as_string(hide_password=False))
