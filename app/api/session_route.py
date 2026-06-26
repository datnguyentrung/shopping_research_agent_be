from typing import Optional, Any

from fastapi import APIRouter, Query, Depends, HTTPException
from sqlalchemy import Boolean, text
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID

# Import 2 hàm xịn bạn vừa viết
from app.core.security import get_db_session, get_current_user_optional
from app.agents.session_store import session_service
from app.schemas.page_schema import PageResponse
from app.schemas.session_schema import SessionResponse

router = APIRouter(prefix="/sessions", tags=["session"])


@router.get("", response_model=PageResponse[SessionResponse])
async def list_sessions_by_user_id(
        current_user: Optional[UUID] = Depends(get_current_user_optional),

        limit: int = Query(10, ge=1, description="Số lượng lấy ra"),
        offset: int = Query(0, ge=0, description="Vị trí bắt đầu"),
        sort_dir: str = Query("desc", description="Hướng sắp xếp (asc/desc)"),

        # Riêng search mặc định là None thì giữ nguyên | None
        search: str | None = Query(None, description="Từ khóa tìm kiếm"),

        db: AsyncSession = Depends(get_db_session)
) -> PageResponse[SessionResponse]:
    final_user_id = str(current_user) if current_user else "guest"
    direction = "DESC" if sort_dir.lower() == "desc" else "ASC"

    # Sử dụng toán tử ->> để bóc tách key từ cột JSON/JSONB 'state'
    query_items = text(f"""
            SELECT 
                id, 
                state->>'vi_keyword' as vi_keyword,
                create_time,
                update_time
            FROM sessions
            WHERE user_id = :user_id AND app_name = :app_name
            ORDER BY update_time {direction}
            LIMIT :limit OFFSET :offset
        """)

    query_total = text("""
                       SELECT COUNT(*)
                       FROM sessions
                       WHERE user_id = :user_id
                         AND app_name = :app_name
                       """)

    params = {
        "user_id": final_user_id,
        "app_name": "Shopping_Research_Agent",
        "limit": limit,
        "offset": offset
    }

    # Thực thi các câu lệnh song song hoặc tuần tự
    result_items = await db.execute(query_items, params)
    result_total = await db.execute(query_total, {"user_id": final_user_id, "app_name": "Shopping_Research_Agent"})

    total = result_total.scalar() or 0
    rows = result_items.fetchall()

    # Tạo danh sách kết quả dựa trên các row data trả về
    items = [
        SessionResponse(
            user_id=final_user_id,
            id=row.id,
            title=row.vi_keyword,
            create_time=row.create_time,
            update_time=row.update_time
        )
        for row in rows
    ]

    return PageResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_next=(offset + limit) < total
    )


from fastapi import HTTPException
from sqlalchemy import text


@router.delete("/{session_id}", response_model=bool)
async def delete_session(
        session_id: str,
        current_user: Optional[UUID] = Depends(get_current_user_optional),
) -> bool | None:
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Bạn cần đăng nhập để thực hiện hành động này."
        )

    effective_user_id = str(current_user) if current_user else None

    try:
        await session_service.delete_session(
            app_name="Shopping_Research_Agent",
            user_id=effective_user_id,
            session_id=session_id
        )
    except Exception as e:
        print(f"Error deleting session: {e}")
        return False
