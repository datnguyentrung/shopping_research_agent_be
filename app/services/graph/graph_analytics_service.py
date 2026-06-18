import logging
import traceback
from app.core.neo4j_client import Neo4jClient
from app.core.database import AsyncSessionLocal
from app.repositories.user_style_repository import UserStyleRepository

logger = logging.getLogger(__name__)


def _get_neo4j_session():
    """Tạo session Neo4j với database name đúng (đồng nhất với sync_to_neo4j.py)."""
    driver = Neo4jClient.get_driver()
    db_name = Neo4jClient.database_name
    if db_name:
        return driver.session(database=db_name)
    return driver.session()


class GraphAnalyticsService:

    @staticmethod
    async def run_collaborative_filtering_job():
        """
            [BATCH JOB] Thuật toán đồ thị chạy ngầm.
            Tìm kiếm các quy luật ngầm dựa trên mối quan hệ đám đông:
            Nếu các User cùng gu thường thích các nhóm danh mục giống nhau,
            hệ thống sẽ tự động cập nhật/làm giàu điểm số phong cách cho User đó.

            Tối ưu: giảm từ O(U×C×P×S) bằng cách:
            1. shared_count >= 2 → lọc noise sớm, chỉ giữ peer có đủ tương tác chung
            2. Chỉ recommend style từ Category mà User chưa like → tránh redundant
            3. LIMIT 5000 tổng kết quả → chặn tràn bộ nhớ khi user base lớn
            4. Trả về implicit_score đã nhân trọng số ngay trong Cypher
        """
        logger.info("[Batch Job] Bat dau chay thuat toan phan tich do thi ngam...")

        query = """
            // Step 1: Tìm peer users có chung ít nhất 2 category đã like
            MATCH (u:User)-[:SWIPED_LIKE]->(c:Category)<-[:SWIPED_LIKE]-(peer:User)
            WHERE u <> peer
            WITH u, peer, count(c) AS shared_count
            WHERE shared_count >= 2

            // Step 2: Lấy style từ categories peer đã like mà user CHƯA like
            MATCH (peer)-[:SWIPED_LIKE]->(rec:Category)-[:HAS_DEFAULT_STYLE]->(s:Style)
            WHERE NOT (u)-[:SWIPED_LIKE]->(rec)

            // Step 3: Gom theo user + style, nhân trọng số ngay trong query
            WITH u.id AS userId, s.style_name AS styleName,
                 count(DISTINCT rec) AS implicit_score
            WITH userId, styleName, implicit_score * 0.5 AS weighted_score
            ORDER BY weighted_score DESC
            LIMIT 5000
            RETURN userId, styleName, weighted_score AS implicit_score
        """

        try:
            with _get_neo4j_session() as session:
                result = session.run(query)

                # Gom kết quả phân tích theo từng User
                updates_map = {}
                for record in result:
                    uid = record["userId"]
                    style = record["styleName"]
                    score = float(record["implicit_score"])

                    if uid not in updates_map:
                        updates_map[uid] = {}
                    updates_map[uid][style] = score

                # Nạp ngược dữ liệu đã chiết xuất vào PostgreSQL bằng Bulk Upsert
                if updates_map:
                    async with AsyncSessionLocal() as db:
                        repo = UserStyleRepository(db)
                        for user_str_id, styles_score in updates_map.items():
                            from uuid import UUID
                            user_uuid = UUID(user_str_id)

                            # Cập nhật đè dữ liệu, làm giàu profile mà không block API ban ngày
                            await repo.bulk_upsert_scores(
                                user_id=user_uuid,
                                styles_to_update=styles_score,
                                decay_factor=0.9 # Định nghĩa sự "lãng quên" tại đây
                            )

            logger.info(f"[Batch Job] Hoan tat phan tich cho {len(updates_map)} nguoi dung.")

        except Exception as e:
            logger.error(f"[Batch Job] That bai khi phan tich do thi: {e}\n{traceback.format_exc()}")
