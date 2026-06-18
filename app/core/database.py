

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import declarative_base
from sqlalchemy.engine import URL

from app.core.config import settings

# 1. KHAI BÁO CÁC THAM SỐ
DB_HOST = settings.DB_HOST
DB_PORT = 5432
DB_NAME = settings.DB_NAME
DB_USER = settings.DB_USER
DB_PASSWORD = settings.DB_PASSWORD

# 2. TẠO CHUỖI KẾT NỐI TỰ ĐỘNG
SQLALCHEMY_DATABASE_URL = URL.create(
    drivername="postgresql+asyncpg",
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=DB_PORT,
    database=DB_NAME
)

# 3. KHỞI TẠO ASYNC ENGINE
engine = create_async_engine(
    SQLALCHEMY_DATABASE_URL,
    pool_pre_ping=True
)

# 4. KHỞI TẠO ASYNC SESSION FACTORY
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)

# 5. BASE CLASS CHO ENTITIES
Base = declarative_base()
