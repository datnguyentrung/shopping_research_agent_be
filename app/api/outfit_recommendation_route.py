# app/api/outfit_recommendation_route.py
import logging
import os
import time
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Form, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.security import get_db_session, get_current_user_optional
from app.schema.recommendation_schemas import PersonalizedRecommendationResponse
from app.services.virtual_try_on.personalized_recommendation_service import (
    get_personalized_outfit_recommendations,
)
from app.utils.download_image_from_url import download_image_from_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/recommend", tags=["outfit-recommendation"])


@router.post(
    "",
    response_model=list[PersonalizedRecommendationResponse],
    summary="Gợi ý trang phục cá nhân hóa",
)
async def recommend_outfit(
        # ── Required ──
        person_image_url: Optional[str] = Form(
            None, description="Ảnh người dùng (bắt buộc)"),
        # ── Optional ──
        product_image_url: Optional[str] = Form(
            None, description="URL ảnh sản phẩm (áo hoặc quần)"
        ),
        product_name: Optional[str] = Form(
            None, description="Tên sản phẩm nếu không có URL ảnh"
        ),
        # ── Auth & DB ──
        db: Session = Depends(get_db_session),
        current_user: Optional[UUID] = Depends(get_current_user_optional),
):
    """
    **Luồng hoạt động:**

    - **Có `product_image_url` hoặc `product_name`:**
      Vision Agent phân tích category → tìm đồ *phối*.
      Upper-body → Lower-body | Lower-body → Upper-body | Full-body → cả 2.

    - **Không có sản phẩm:**
      Tìm cả Upper-body và Lower-body dựa trên style của người dùng (chạy song song).

    Mỗi category trả về **5–10 sản phẩm** đã được AI rerank.

    **Luồng gọi hàm chi tiết:**

    1. get_personalized_outfit_recommendations(user_image_path, product_image_url, product_name)
       └─ Step A: [Parallel] Fetch user's top 3 styles + Analyze person image
       └─ Step B: [If product] Detect product category (via Vision AI or heuristics)
       └─ Step C: [Parallel] For each complementary category:
          └─ Build search query (base keywords + styles + person context)
          └─ run_parallel_searches(keyword_vi) → Vertex + Serper APIs
          └─ rank_products_with_llm_stream(...) → AI reranking
       └─ Return: list[PersonalizedRecommendationResponse]
          - product_category: "Upper-body" | "Lower-body" | "Full-body"
          - products: List[CapturedData] (5-10 items each)
    """
    # ─────────────────────────────────────────────────────────────
    # STEP 0: LOG API Entry Point
    # ─────────────────────────────────────────────────────────────
    logger.info(
        "[API:recommend_outfit] ⟿ Endpoint gọi | "
        "user_id=%s | product_image_url=%s | product_name=%s | guest=%s",
        current_user,
        "✓ có URL" if product_image_url else "✗ không có",
        f"'{product_name}'" if product_name else "✗ không có",
        "yes" if current_user is None else "no",
    )

    # ─────────────────────────────────────────────────────────────
    # STEP 1: Validation - person_image_url bắt buộc
    # ─────────────────────────────────────────────────────────────
    if not person_image_url:
        logger.error("[API:recommend_outfit] ✗ Validation failed: person_image_url is required (None)")
        raise HTTPException(
            status_code=400,
            detail="person_image_url là bắt buộc. Vui lòng cung cấp URL ảnh người dùng."
        )

    logger.info("[API:recommend_outfit] ✓ Validation passed | person_image_url len=%d", len(person_image_url))

    if not product_image_url and not product_name:
        if current_user is None:
            logger.warning("[API:recommend_outfit] ⚠ Guest account, no product info → will search general styles")

    # -----     Giữ nguyên phần này, không được xóa        -----
    # with open(file_path, "r", encoding="utf-8") as file:
    #     data = json.load(file)
    #
    #     # FastAPI sẽ tự động lấy 'data' (là list các dict)
    #     # và parse qua 'list[PersonalizedRecommendationResponse]'
    #     return data

    # Vấn đề 2: Đổi tên biến từ is_garment_temp → is_person_image_temp
    # để phản ánh đúng: tracking ảnh người, không phải sản phẩm
    is_person_image_temp = False
    person_image_path = person_image_url

    if person_image_url.startswith("http://") or person_image_url.startswith("https://"):
        logger.info("[API:recommend_outfit] → Downloading person image from URL...")
        try:
            person_image_path = await download_image_from_url(person_image_url)
            is_person_image_temp = True
            logger.info("[API:recommend_outfit] ✓ Downloaded person image to: %s", person_image_path)
        except Exception as e:
            logger.error("[API:recommend_outfit] ✗ Failed to download person image: %s", e)
            raise HTTPException(
                status_code=400,
                detail=f"Failed to download person image: {str(e)}"
            )
    else:
        logger.info("[API:recommend_outfit] ✓ Using local person image: %s", person_image_path)

    # ─────────────────────────────────────────────────────────────
    # STEP 3: Call get_personalized_outfit_recommendations()
    # ─────────────────────────────────────────────────────────────
    logger.info(
        "[API:recommend_outfit] → Gọi get_personalized_outfit_recommendations() | "
        "user_id=%s | product_image_url=%s | product_name=%s | trace_id=%s",
        current_user,
        "✓" if product_image_url else "✗",
        f"'{product_name}'" if product_name else "✗",
        str(current_user) if current_user else "guest",
    )
    logger.info(
        "[get_personalized_outfit_recommendations →]"
        " STEP A: [Parallel] Fetch user styles + Analyze person image"
    )
    logger.info(
        "[get_personalized_outfit_recommendations →]"
        " STEP B: [If product] Detect category via Vision Agent or heuristics"
    )
    logger.info(
        "[get_personalized_outfit_recommendations →]"
        " STEP C: [Parallel] For each category → Search + Rerank"
        " (run_parallel_searches + rank_products_with_llm_stream)"
    )

    start_time = time.time()
    results = None  # Initialize to handle exception cases
    try:
        results = await get_personalized_outfit_recommendations(
            db=db,
            user_id=current_user,
            user_image_path=person_image_path,
            product_image_url=product_image_url,
            product_name=product_name,
            trace_id=str(current_user) if current_user else "guest",
        )
        elapsed = time.time() - start_time
        logger.info(
            "[API:recommend_outfit] ✓ get_personalized_outfit_recommendations() completed in %.2fs | "
            "returned %d category group(s)",
            elapsed,
            len(results),
        )
    except Exception as e:
        elapsed = time.time() - start_time
        logger.error(
            "[API:recommend_outfit] ✗ get_personalized_outfit_recommendations() failed after %.2fs | error: %s",
            elapsed,
            str(e),
            exc_info=True,
        )
        raise

    finally:
        # ─────────────────────────────────────────────────────────────
        # STEP 4: Cleanup temp person image
        # ─────────────────────────────────────────────────────────────
        if is_person_image_temp and os.path.exists(person_image_path):
            try:
                os.remove(person_image_path)
                logger.info("[API:recommend_outfit] ✓ Cleaned up temp person image: %s", person_image_path)
            except Exception as e:
                logger.warning("[API:recommend_outfit] ⚠ Failed to cleanup temp image: %s", e)

    # ─────────────────────────────────────────────────────────────
    # STEP 5: Validate & Log Response Structure
    # ─────────────────────────────────────────────────────────────
    if not results:
        logger.error("[API:recommend_outfit] ✗ No results returned")
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy sản phẩm phù hợp. Vui lòng thử lại với từ khóa khác.",
        )

    # Log response structure chi tiết
    logger.info("[API:recommend_outfit] → Response structure:")
    total_products = 0
    for idx, recommendation in enumerate(results):
        category = recommendation.product_category.value
        num_products = len(recommendation.products)
        total_products += num_products
        logger.info(
            "[API:recommend_outfit] %d. Category=%s | products=%d",
            idx + 1,
            category,
            num_products,
        )
        # Log chi tiết từng product
        for prod_idx, product in enumerate(recommendation.products[:3]):  # Log first 3 products
            logger.debug(
                "[API:recommend_outfit]   ├─ Product %d: id=%s | name=%s | price=%.0f | rating=%.1f | shop=%s",
                prod_idx + 1,
                product.product_id,
                product.name[:50],  # Truncate long names
                product.price_current,
                product.rating_star,
                product.shop.shop_name if product.shop else "Unknown",
            )
        if len(recommendation.products) > 3:
            logger.debug(
                "[API:recommend_outfit]   └─ ... và %d sản phẩm khác",
                len(recommendation.products) - 3,
            )

    logger.info(
        "[API:recommend_outfit] ✓ Final response: %d category(ies) with %d total product(s)",
        len(results),
        total_products,
    )

    return results
