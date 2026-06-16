from google.adk.sessions import DatabaseSessionService
from sqlalchemy.engine import URL
from app.core.config import settings

# 1. Tái sử dụng chính xác các tham số kết nối Supabase từ cấu hình của bạn
DB_HOST = settings.DB_HOST
DB_PORT = 5432  # Cổng chuẩn của Supabase
DB_NAME = settings.DB_NAME
DB_USER = settings.DB_USER
DB_PASSWORD = settings.DB_PASSWORD

# 2. Tạo chuỗi URL kết nối động nhưng ép Driver sang dạng Async cho Google ADK nuốt được
ADK_ASYNC_URL = URL.create(
    drivername="postgresql+asyncpg",  # Bắt buộc phải là asyncpg cho ADK
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=DB_PORT,
    database=DB_NAME
)

# 3. Khởi tạo dịch vụ Session của ADK trỏ thẳng lên Supabase
# Sử dụng phương thức .render_as_string(hide_password=False) để truyền chuỗi kết nối chuẩn vào ADK
session_service = DatabaseSessionService(db_url=ADK_ASYNC_URL.render_as_string(hide_password=False))