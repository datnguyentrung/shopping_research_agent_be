import datetime
import logging
from uuid import UUID

from app.core.config.data import CATEGORY_KEYWORD_MAPPING, STYLE_KEYWORD_MAPPING
from app.core.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)


class GraphTrackingService:

    @staticmethod
    def _get_style_from_option(option_text: str) -> str:
        """Helper: Tìm tên Style từ câu trả lời Questionnaire"""
        opt_lower = str(option_text).lower()
        for style, keywords in STYLE_KEYWORD_MAPPING.items():
            if any(kw in opt_lower for kw in keywords):
                return style
        return "other"

    @staticmethod
    def log_swipe_action(user_id: UUID, product_name: str, action: str, reason: str = ""):
        """
        Ghi nhận hành vi Vuốt (Swipe) của User vào Graph.
        Sẽ nối: (User) -> [SWIPED_LIKE / SWIPED_DISLIKE] -> (Category)
        """
        if not user_id or not product_name:
            return

        driver = Neo4jClient.get_driver()
        db_name = Neo4jClient.database_name
        timestamp = datetime.datetime.now().isoformat()

        # Chọn loại quan hệ dựa trên action
        rel_type = "SWIPED_LIKE" if action == "like" else "SWIPED_DISLIKE"

        # Tối ưu thuật toán Cypher: Lấy tên sản phẩm bóc tách tìm Category có độ dài lớn nhất khớp với tên
        # Ví dụ: "Áo thun nam mát mẻ" sẽ khớp với Category "Áo thun nam" thay vì chỉ khớp "Áo"
        query = f"""
            MERGE (u:User {{id: $user_id}})
            WITH u

            // Tìm Category mà tên của nó nằm trong tên sản phẩm khách vừa swipe
            MATCH (c:Category) 
            WHERE toLower($product_name) CONTAINS toLower(c.name_vi)
            WITH u, c 
            ORDER BY size(c.name_vi) DESC LIMIT 1

            MERGE (u)-[r:{rel_type}]->(c)
            ON CREATE SET r.count = 1, r.last_updated = $timestamp, r.reason = $reason
            ON MATCH SET r.count = r.count + 1, r.last_updated = $timestamp, r.reason = $reason
        """
        try:
            with driver.session(database=db_name) as session:
                session.run(query, user_id=str(user_id), product_name=product_name, timestamp=timestamp, reason=reason)
                logger.info(f"🔗 [Graph] Đã lưu log Swipe '{action}' cho User {user_id}")
        except Exception as e:
            logger.error(f"[Graph Tracking] Lỗi log_swipe_action: {e}")

    @staticmethod
    def log_questionnaire_action(user_id: UUID, selected_options: list):
        """
        Ghi nhận hành vi Trả lời bảng hỏi (Questionnaire) vào Graph.
        Sẽ nối: (User) -> [EXPLICITLY_PREFERS] -> (Style)
        """
        if not user_id or not selected_options:
            return

        driver = Neo4jClient.get_driver()
        db_name = Neo4jClient.database_name
        timestamp = datetime.datetime.now().isoformat()

        for option in selected_options:
            style_name = GraphTrackingService._get_style_from_option(option)
            if style_name == "other":
                continue  # Bỏ qua nếu không map được ra style cụ thể

            query = """
                MERGE (u:User {id: $user_id})
                WITH u
                MATCH (s:Style {style_name: $style_name})

                MERGE (u)-[r:EXPLICITLY_PREFERS]->(s)
                ON CREATE SET r.weight = 3.0, r.last_updated = $timestamp
                ON MATCH SET r.weight = r.weight + 3.0, r.last_updated = $timestamp
            """
            try:
                with driver.session(database=db_name) as session:
                    session.run(query, user_id=str(user_id), style_name=style_name, timestamp=timestamp)
                    logger.info(f"🔗 [Graph] Đã lưu log Questionnaire cho User {user_id} -> {style_name}")
            except Exception as e:
                logger.error(f"[Graph Tracking] Lỗi log_questionnaire_action: {e}")

    @staticmethod
    def get_outfit_pairing_logic(style_names: list[str], limit: int = 3) -> list[dict]:
        """
        [GraphRAG Step 1] Truy vấn Knowledge Graph để lấy bộ quy tắc phối đồ.
        """
        if not style_names:
            return []

        driver = Neo4jClient.get_driver()
        db_name = Neo4jClient.database_name

        query = """
        MATCH (top:Category)-[:BELONGS_TO_MACRO]->(:MacroCategory {name: 'Upper-body'})
        MATCH (bottom:Category)-[:BELONGS_TO_MACRO]->(:MacroCategory {name: 'Lower-body'})

        MATCH (top)-[:HAS_DEFAULT_STYLE]->(s:Style)
        MATCH (bottom)-[:HAS_DEFAULT_STYLE]->(s)
        WHERE s.style_name IN $style_names

        MATCH (top)-[rel:PAIRS_WELL_WITH]->(bottom)

        RETURN top.name_vi AS Top, bottom.name_vi AS Bottom, rel.reason AS Reason
        LIMIT $limit
        """

        pairs = []
        try:
            with driver.session(database=db_name) as session:
                result = session.run(query, style_names=style_names, limit=limit)
                for record in result:
                    pairs.append({
                        "Top": record["Top"],
                        "Bottom": record["Bottom"],
                        "Style": record["Style"],
                        "Reason": record["Reason"]
                    })
        except Exception as e:
            logger.error(f"Lỗi khi truy vấn Knowledge Graph (PAIRS_WELL_WITH): {e}")

        return pairs