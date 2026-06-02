import datetime
import logging
import traceback
from uuid import UUID

from app.core.config.data import CATEGORY_KEYWORD_MAPPING, STYLE_KEYWORD_MAPPING
from app.core.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)


def _get_neo4j_session():
    """Tạo session Neo4j với database name đúng (đồng nhất với sync_to_neo4j.py)."""
    driver = Neo4jClient.get_driver()
    db_name = Neo4jClient.database_name
    # Neo4j Python driver: database=None hoặc database="" → dùng default database
    if db_name:
        return driver.session(database=db_name)
    return driver.session()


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
    def _ensure_user_node(user_id_str: str):
        """Tạo node User nếu chưa tồn tại (chạy riêng biệt, không phụ thuộc MATCH)."""
        query = "MERGE (u:User {id: $user_id}) SET u.last_active = $timestamp"
        try:
            with _get_neo4j_session() as session:
                session.run(query, user_id=user_id_str, timestamp=datetime.datetime.now().isoformat())
        except Exception as e:
            logger.error(f"[Graph Tracking] Loi _ensure_user_node cho {user_id_str}: {e}\n{traceback.format_exc()}")

    @staticmethod
    def log_swipe_action(user_id: UUID, product_name: str, action: str, reason: str = ""):
        """
        Ghi nhận hành vi Vuốt (Swipe) của User vào Graph.
        Sẽ nối:
        1. (User) -> [SWIPED_LIKE / SWIPED_DISLIKE] -> (Category)
        2. (User) -> [IMPLICITLY_PREFERS] -> (Style) (Đồng bộ với PostgreSQL)
        """
        if not user_id or not product_name:
            return

        user_id_str = str(user_id)
        timestamp = datetime.datetime.now().isoformat()
        rel_type = "SWIPED_LIKE" if action == "like" else "SWIPED_DISLIKE"

        # 1. Đảm bảo User node tồn tại (độc lập với logic Category)
        GraphTrackingService._ensure_user_node(user_id_str)

        try:
            with _get_neo4j_session() as session:
                # ==========================================
                # LUỒNG A: GHI NHẬN LÊN CATEGORY (Giữ nguyên)
                # ==========================================
                query_category = f"""
                        MATCH (u:User {{id: $user_id}})
                        MATCH (c:Category)
                        WHERE toLower($product_name) CONTAINS toLower(c.name_vi)
                        WITH u, c ORDER BY size(c.name_vi) DESC LIMIT 1
                        MERGE (u)-[r:{rel_type}]->(c)
                        ON CREATE SET r.count = 1, r.last_updated = $timestamp, r.reason = $reason
                        ON MATCH SET r.count = r.count + 1, r.last_updated = $timestamp, r.reason = $reason
                    """
                session.run(query_category, user_id=user_id_str, product_name=product_name, timestamp=timestamp,
                            reason=reason)

                # ==========================================
                # LUỒNG B: GHI NHẬN LÊN STYLE (ĐỒNG BỘ VỚI POSTGRES)
                # ==========================================
                product_name_lower = product_name.lower()
                matched_styles = []

                # Quét tên sản phẩm để map ra các Style tương ứng (Giống hệt StyleScoringService)
                for style_id, keywords in STYLE_KEYWORD_MAPPING.items():
                    if any(kw in product_name_lower for kw in keywords):
                        matched_styles.append(style_id)

                if matched_styles:
                    # Like thì cộng 1.0, Dislike thì trừ 1.0
                    weight_change = 1.0 if action == "like" else -1.0

                    query_style = """
                            UNWIND $styles AS style_name
                            MATCH (u:User {id: $user_id})
                            MERGE (s:Style {style_name: style_name})
                            MERGE (u)-[r:IMPLICITLY_PREFERS]->(s)
                            ON CREATE SET r.weight = $weight_change, r.last_updated = $timestamp
                            ON MATCH SET r.weight = r.weight + $weight_change, r.last_updated = $timestamp
                        """
                    session.run(
                        query_style,
                        user_id=user_id_str,
                        styles=matched_styles,
                        weight_change=weight_change,
                        timestamp=timestamp
                    )

                logger.info(f"[Graph] Saved swipe '{action}' for User {user_id_str}. Implicit Styles: {matched_styles}")

        except Exception as e:
            logger.error(f"[Graph Tracking] Loi log_swipe_action: {e}\n{traceback.format_exc()}")

    @staticmethod
    def log_questionnaire_action(user_id: UUID, selected_options: list):
        """
        Ghi nhận hành vi Trả lời bảng hỏi (Questionnaire) vào Graph.
        Sẽ nối: (User) -> [EXPLICITLY_PREFERS] -> (Style)
        """
        if not user_id or not selected_options:
            return

        user_id_str = str(user_id)
        timestamp = datetime.datetime.now().isoformat()

        # 1. Đảm bảo User node tồn tại (luôn tạo, kể cả khi không map được style)
        GraphTrackingService._ensure_user_node(user_id_str)

        # 2. Lặp qua từng option, map sang Style và tạo quan hệ
        for option in selected_options:
            style_name = GraphTrackingService._get_style_from_option(option)
            if style_name == "other":
                logger.debug(f"[Graph] Questionnaire option '{option}' khong map duoc style, skip.")
                continue

            query = """
                MATCH (u:User {id: $user_id})
                MATCH (s:Style {style_name: $style_name})
                MERGE (u)-[r:EXPLICITLY_PREFERS]->(s)
                ON CREATE SET r.weight = 3.0, r.last_updated = $timestamp
                ON MATCH SET r.weight = r.weight + 3.0, r.last_updated = $timestamp
            """
            try:
                with _get_neo4j_session() as session:
                    session.run(query, user_id=user_id_str, style_name=style_name, timestamp=timestamp)
                    logger.info(f"[Graph] Saved questionnaire: User {user_id_str} -> {style_name}")
            except Exception as e:
                logger.error(f"[Graph Tracking] Loi log_questionnaire_action: {e}\n{traceback.format_exc()}")

    @staticmethod
    def get_outfit_pairing_logic(style_names: list[str], limit: int = 3) -> list[dict]:
        """
        [GraphRAG Step 1] Truy vấn Knowledge Graph để lấy bộ quy tắc phối đồ.
        """
        if not style_names:
            return []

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
            with _get_neo4j_session() as session:
                result = session.run(query, style_names=style_names, limit=limit)
                for record in result:
                    pairs.append({
                        "Top": record["Top"],
                        "Bottom": record["Bottom"],
                        "Style": record["Style"],
                        "Reason": record["Reason"]
                    })
        except Exception as e:
            logger.error(f"[Graph Tracking] Loi get_outfit_pairing_logic: {e}\n{traceback.format_exc()}")

        return pairs
