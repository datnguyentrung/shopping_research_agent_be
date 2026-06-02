import datetime
import logging
import re
import traceback
from typing import Optional
from uuid import UUID

from app.core.config.data import STYLE_KEYWORD_MAPPING
from app.core.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)

# Pre-compile word-boundary patterns cho style keyword matching (chia sẻ với StyleScoringService)
_STYLE_PATTERNS = {
    style: [re.compile(r'\b' + re.escape(kw) + r'\b') for kw in keywords]
    for style, keywords in STYLE_KEYWORD_MAPPING.items()
}


def _get_neo4j_session():
    """Tạo session Neo4j với database name đúng (đồng nhất với sync_to_neo4j.py)."""
    driver = Neo4jClient.get_driver()
    db_name = Neo4jClient.database_name
    # Neo4j Python driver: database=None hoặc database="" → dùng default database
    if db_name:
        return driver.session(database=db_name)
    return driver.session()


def _extract_category_tokens(text: str) -> list[str]:
    """
    Trích xuất các token có nghĩa từ product_name để query full-text index.
    Loại bỏ stopwords tiếng Việt phổ biến để giảm noise.
    """
    _STOPWORDS = {
        "và", "của", "có", "không", "cho", "được", "với", "này", "đó",
        "là", "các", "những", "trong", "để", "về", "sẽ", "một", "nhưng",
    }
    tokens = re.findall(r'[\w]+', text.lower())
    return [t for t in tokens if t not in _STOPWORDS and len(t) >= 2]


class GraphTrackingService:

    @staticmethod
    def _get_style_from_option(option_text: str) -> str:
        """Helper: Tìm tên Style từ câu trả lời Questionnaire (word-boundary matching)."""
        opt_lower = str(option_text).lower()
        for style, patterns in _STYLE_PATTERNS.items():
            if any(p.search(opt_lower) for p in patterns):
                return style
        return "other"

    @staticmethod
    def log_swipe_action(user_id: UUID, product_name: str, action: str, reason: str = ""):
        """
        Ghi nhận hành vi Vuốt (Swipe) của User vào Graph — 1 session duy nhất.
        Sẽ nối:
        1. (User) -> [SWIPED_LIKE / SWIPED_DISLIKE] -> (Category)
        2. (User) -> [IMPLICITLY_PREFERS] -> (Style) (Đồng bộ với PostgreSQL)
        """
        if not user_id or not product_name:
            return

        user_id_str = str(user_id)
        timestamp = datetime.datetime.now().isoformat()
        rel_type = "SWIPED_LIKE" if action == "like" else "SWIPED_DISLIKE"

        try:
            with _get_neo4j_session() as session:

                # ==========================================
                # STEP 0: MERGE User node (thay thế _ensure_user_node riêng biệt)
                # ==========================================
                session.run(
                    "MERGE (u:User {id: $user_id}) SET u.last_active = $timestamp",
                    user_id=user_id_str, timestamp=timestamp
                )

                # ==========================================
                # LUỒNG A: GHI NHẬN LÊN CATEGORY (Full-text index thay CONTAINS)
                # ==========================================
                tokens = _extract_category_tokens(product_name)
                if tokens:
                    # Xây query string cho full-text index: AND giữa các token
                    # Dùng CALL db.index.fulltext.queryNodes thay vì MATCH + CONTAINS
                    ft_query = " AND ".join(tokens)

                    query_category = f"""
                        CALL db.index.fulltext.queryNodes("category_name_ft", $ft_query) YIELD node AS c
                        WITH c ORDER BY size(c.name_vi) DESC LIMIT 1
                        MATCH (u:User {{id: $user_id}})
                        MERGE (u)-[r:{rel_type}]->(c)
                        ON CREATE SET r.count = 1, r.last_updated = $timestamp, r.reason = $reason
                        ON MATCH SET r.count = r.count + 1, r.last_updated = $timestamp, r.reason = $reason
                    """
                    session.run(query_category, user_id=user_id_str, ft_query=ft_query,
                                timestamp=timestamp, reason=reason)

                # ==========================================
                # LUỒNG B: GHI NHẬN LÊN STYLE (ĐỒNG BỘ VỚI POSTGRES)
                # ==========================================
                product_name_lower = product_name.lower()
                matched_styles = []

                for style_id, patterns in _STYLE_PATTERNS.items():
                    if any(p.search(product_name_lower) for p in patterns):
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
        Ghi nhận hành vi Trả lời bảng hỏi (Questionnaire) vào Graph — 1 session duy nhất.
        Sẽ nối: (User) -> [EXPLICITLY_PREFERS] -> (Style)
        """
        if not user_id or not selected_options:
            return

        user_id_str = str(user_id)
        timestamp = datetime.datetime.now().isoformat()

        # Map options sang style names
        style_updates = []
        for option in selected_options:
            style_name = GraphTrackingService._get_style_from_option(option)
            if style_name == "other":
                logger.debug(f"[Graph] Questionnaire option '{option}' khong map duoc style, skip.")
                continue
            style_updates.append(style_name)

        if not style_updates:
            return

        try:
            with _get_neo4j_session() as session:
                # STEP 0: MERGE User node trong cùng session
                session.run(
                    "MERGE (u:User {id: $user_id}) SET u.last_active = $timestamp",
                    user_id=user_id_str, timestamp=timestamp
                )

                # Gộp tất cả style updates thành 1 truy vấn UNWIND duy nhất
                query = """
                    UNWIND $style_names AS style_name
                    MATCH (u:User {id: $user_id})
                    MERGE (s:Style {style_name: style_name})
                    MERGE (u)-[r:EXPLICITLY_PREFERS]->(s)
                    ON CREATE SET r.weight = 3.0, r.last_updated = $timestamp
                    ON MATCH SET r.weight = r.weight + 3.0, r.last_updated = $timestamp
                """
                session.run(query, user_id=user_id_str, style_names=style_updates, timestamp=timestamp)

                logger.info(f"[Graph] Saved questionnaire: User {user_id_str} -> {style_updates}")

        except Exception as e:
            logger.error(f"[Graph Tracking] Loi log_questionnaire_action: {e}\n{traceback.format_exc()}")

    @staticmethod
    def get_outfit_pairing_logic(style_names: list[str], product_name: Optional[str] = None, limit: int = 4) -> list[
        dict]:
        """
        [GraphRAG] Tìm kiếm các quy tắc phối đồ tương thích từ Graph.
        Đã sửa lỗi gọi sai macro_name và bổ sung key 'Style' để tránh sập luồng LLM.
        """
        if not style_names:
            style_names = ["Casual", "Elegant"]

        tokens = _extract_category_tokens(product_name) if product_name else []

        if tokens:
            ft_query = " OR ".join(tokens[:3])

            # Sửa thuộc tính: Dùng m1.name và m2.name (Tên của node MacroCategory) thay vì c.macro_name
            query = """
                    CALL db.index.fulltext.queryNodes("category_name_ft", $ft_query) YIELD node AS target_cat, score
                    MATCH (target_cat)-[:BELONGS_TO_MACRO]->(m1:MacroCategory)
                    MATCH (other_cat:Category)-[:BELONGS_TO_MACRO]->(m2:MacroCategory)

                    // Khôi phục MATCH Style nhưng không ép c1 và c2 phải chung 1 style, 
                    // chỉ cần target_cat thuộc style của người dùng để lấy được tên Style ra làm text
                    OPTIONAL MATCH (target_cat)-[:HAS_DEFAULT_STYLE]->(s:Style)
                    WHERE s.style_name IN $style_names

                    MATCH (target_cat)-[rel:PAIRS_WELL_WITH]-(other_cat)

                    RETURN target_cat.name_vi AS Target, 
                           m1.name AS TargetMacro,
                           other_cat.name_vi AS Companion, 
                           m2.name AS CompanionMacro,
                           rel.reason AS Reason,
                           coalesce(s.style_name, "Phối hợp") AS StyleName
                    ORDER BY score DESC, rel.weight DESC
                    LIMIT $limit
                    """

            pairs = []
            try:
                with _get_neo4j_session() as session:
                    result = session.run(query, ft_query=ft_query, style_names=style_names, limit=limit)
                    for record in result:
                        pairs.append({
                            "Target": record["Target"],
                            "TargetMacro": record["TargetMacro"],
                            "Companion": record["Companion"],
                            "CompanionMacro": record["CompanionMacro"],
                            "Reason": record["Reason"],
                            "Style": record["StyleName"]  # <-- ĐẢM BẢO KHÓA 'Style' LUÔN TỒN TẠI
                        })
                if pairs:
                    return pairs
            except Exception as e:
                logger.error(f"[Graph Tracking] Loi query phối đồ nâng cao: {e}")

        # Fallback query mặc định nếu không match được sản phẩm nào
        query_fallback = """
                MATCH (c1:Category)-[rel:PAIRS_WELL_WITH]->(c2:Category)
                OPTIONAL MATCH (c1)-[:HAS_DEFAULT_STYLE]->(s:Style)
                RETURN c1.name_vi AS Target, "Upper-body" AS TargetMacro, 
                       c2.name_vi AS Companion, "Lower-body" AS CompanionMacro, 
                       rel.reason AS Reason, coalesce(s.style_name, "Thời trang") AS StyleName
                LIMIT $limit
                """
        pairs = []
        try:
            with _get_neo4j_session() as session:
                result = session.run(query_fallback, limit=limit)
                for record in result:
                    pairs.append({
                        "Target": record["Target"],
                        "TargetMacro": record["TargetMacro"],
                        "Companion": record["Companion"],
                        "CompanionMacro": record["CompanionMacro"],
                        "Reason": record["Reason"],
                        "Style": record["StyleName"]  # <-- ĐẢM BẢO KHÓA 'Style' LUÔN TỒN TẠI
                    })
        except Exception as e:
            logger.error(f"[Graph Tracking] Loi get_outfit_pairing_logic fallback: {e}")

        return pairs
