import logging
from app.core.neo4j_client import Neo4jClient
from app.core.database import SessionLocal
from app.repositories.user_style_repository import UserStyleRepository

logger = logging.getLogger(__name__)

class GraphAnalyticsService:

    @staticmethod
    def run_collaborative_filtering_job():
        """
            [BATCH JOB] Thuật toán đồ thị chạy ngầm.
            Tìm kiếm các quy luật ngầm dựa trên mối quan hệ đám đông:
            Nếu các User cùng gu thường thích các nhóm danh mục giống nhau,
            hệ thống sẽ tự động cập nhật/làm giàu điểm số phong cách cho User đó.
        """
        logger.info("🔮 [Batch Job] Bắt đầu chạy thuật toán phân tích đồ thị ngầm...")

        driver = Neo4jClient.get_driver()
        db_name = Neo4jClient.database_name

        # Câu lệnh Cypher phân tích nâng cao: Tìm các mối liên kết ẩn chéo nhau
        # Nội suy điểm phong cách dựa trên hành vi tương tác của các User có cùng gu vị
        query = """
            MATCH (u:User)-[:SWIPED_LIKE]->(c:Category)<-[:SWIPED_LIKE]-(peer:User)
            WHERE u <> peer
            MATCH (peer)-[:SWIPED_LIKE]->(rec:Category)-[:HAS_DEFAULT_STYLE]->(s:Style)
            
            // Tính toán trọng số liên kết ẩn dựa trên số lượng tương tác đám đông
            WITH u.id AS userId, s.style_name AS styleName, count(rec) AS implicit_score
            RETURN userId, styleName, implicit_score
        """

        try:
            with driver.session(database=db_name) as session:
                result = session.run(query)

                # Gom kết quả phân tích theo từng User
                updates_map = {}
                for record in result:
                    uid = record["userId"]
                    style = record["styleName"]
                    score = float(record["implicit_score"]) * 0.5  # Trọng số gợi ý gián tiếp (nhẹ hơn trực tiếp)

                    if uid not in updates_map:
                        updates_map[uid] = {}
                    updates_map[uid][style] = score

                # Nạp ngược dữ liệu đã chiết xuất vào PostgreSQL bằng Bulk Upsert
                if updates_map:
                    with SessionLocal() as db:
                        repo = UserStyleRepository(db)
                        for user_str_id, styles_score in updates_map.items():
                            from uuid import UUID
                            user_uuid = UUID(user_str_id)

                            # Cập nhật đè dữ liệu, làm giàu profile mà không block API ban ngày
                            repo.bulk_upsert_scores(user_id=user_uuid, styles_to_update=styles_score)

            logger.info(f"✅ [Batch Job] Đã hoàn tất phân tích và làm giàu dữ liệu cho {len(updates_map)} người dùng.")

        except Exception as e:
            logger.error(f"❌ [Batch Job] Thất bại khi phân tích đồ thị: {e}")