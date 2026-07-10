"""
Shopping Research Agent API
Main application entry point with FastAPI configuration.
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

import agentops
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from agentops.sdk.decorators import trace, agent, operation, tool

from app.core.config import settings
from app.api import chat_router, virtual_try_on_router, websocket_vto_router, session_router, \
    outfit_recommendation_router
from app.core.neo4j_client import Neo4jClient
from app.services import redis_service
from app.services.graph.graph_analytics_service import GraphAnalyticsService

# Configure logging
logging.basicConfig(
    level=settings.LOG_LEVEL,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

if settings.AGENTOPS_API_KEY:
    agentops.init(
        settings.AGENTOPS_API_KEY,
        auto_start_session=False,
        default_tags=[
            "shopping-research-agent",
            "fastapi",
            "google-adk",
            "shopping",
        ],
    )
else:
    logger.warning("AgentOps API key is not configured; tracing is disabled.")

scheduler = BackgroundScheduler()

if settings.GOOGLE_APPLICATION_CREDENTIALS:
    if os.path.exists(settings.GOOGLE_APPLICATION_CREDENTIALS):
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = settings.GOOGLE_APPLICATION_CREDENTIALS
        print(f"✅ Đã cấu hình xác thực từ: {settings.GOOGLE_APPLICATION_CREDENTIALS}")
    else:
        logger.warning(f"⚠️ Cảnh báo: File credential không tồn tại tại: {settings.GOOGLE_APPLICATION_CREDENTIALS}")

logger.debug(f"Đang sử dụng Credential từ: {os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan context manager.
    Handles startup and shutdown events.
    """
    logger.info("🚀 Starting up Shopping Research Agent API...")

    # try:
    #     logger.info("⏳ Initializing Query Category Classifier...")
    #     await asyncio.to_thread(init_classifier_model)
    #     logger.info("✅ All models initialized successfully!")
    # except Exception as e:
    #     logger.error(f"❌ Initialization failed: {str(e)}")
    #     raise e

    try:
        logger.info("⏳ Connecting to Redis...")
        # LỖI 1 ĐÃ SỬA: Thêm chữ await vào đây
        await redis_service.connect()
        logger.info("✅ Redis connected successfully!")
    except Exception as e:
        logger.error(f"❌ Redis connection failed: {str(e)}")
        raise e

        # KHỐI KHỞI TẠO NEO4J ĐƯỢC THÊM VÀO ĐÂY
    try:
        logger.info("⏳ Connecting to Neo4j...")
        await asyncio.to_thread(Neo4jClient.connect)
        logger.info("✅ Neo4j connected successfully!")
    except Exception as e:
        logger.error(f"❌ Neo4j connection failed: {str(e)}")
        raise e

    # ==========================================
    # CẤU HÌNH BATCH JOB CHẠY NGẦM (LOCAL CRON)
    # ==========================================
    try:
        logger.info("⏳ Configuring Background Batch Jobs...")

        # Thiết lập lịch trình: Chạy thuật toán đồ thị vào lúc 2:00 sáng mỗi ngày
        # scheduler.add_job(
        #     GraphAnalyticsService.run_collaborative_filtering_job,
        #     'cron',
        #     hour=2,
        #     minute=0,
        #     id='graph_analytics_daily'
        # )

        scheduler.add_job(
            lambda: asyncio.run(GraphAnalyticsService.run_collaborative_filtering_job()),
            'interval',
            minutes=60,  # Cứ đúng 60 phút chạy 1 lần
            id='graph_analytics_interval'
        )

        # Mẹo Test Local: Để kiểm tra ngay lập tức xem job chạy đúng không mà không cần đợi đến 2h sáng,
        # bạn có thể uncomment dòng dưới đây để nó tự kích hoạt 1 lần ngay khi start app:
        # scheduler.add_job(GraphAnalyticsService.run_collaborative_filtering_job, 'date')

        scheduler.start()
        logger.info("✅ Background Scheduler started successfully!")
    except Exception as e:
        logger.error(f"❌ Failed to start Scheduler: {e}")
        raise e

    logger.info("✨ API is ready to serve requests")

    yield  # Ứng dụng hoạt động tại điểm này

    logger.info("🛑 Shutting down Shopping Research Agent API...")

    try:
        scheduler.shutdown()  # THÊM DÒNG NÀY
        logger.info("✅ Background Scheduler stopped")
    except Exception as e:
        logger.error(f"❌ Error stopping Scheduler: {str(e)}")

    try:
        logger.info("⏳ Closing Neo4j connection...")
        Neo4jClient.close_driver()
        logger.info("✅ Neo4j connection closed successfully")
    except Exception as e:
        logger.error(f"❌ Error closing Neo4j: {str(e)}")

    logger.info("✅ Shutdown completed")


# Initialize FastAPI application
app = FastAPI(
    title="Shopping Research Agent",
    description="AI-powered shopping research on Vietnamese e-commerce platforms",
    version="1.3.0",
    lifespan=lifespan,
    debug=settings.DEBUG,
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:5174"],  # Trong production nên giới hạn lại domain frontend
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add GZIP compression middleware (giúp nén payload trả về, rất tốt cho tốc độ FE)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# Include routers
app.include_router(chat_router)  # Endpoint chat hiện tại
app.include_router(virtual_try_on_router)  # Endpoint research
app.include_router(websocket_vto_router)
app.include_router(session_router)
app.include_router(outfit_recommendation_router)


@app.get("/")
async def root():
    return {"message": "Shopping Research Agent API is running"}


@app.get("/hello/{name}")
async def say_hello(name: str):
    return {"message": f"Hello {name}"}


logger.info("✅ Application initialized")
