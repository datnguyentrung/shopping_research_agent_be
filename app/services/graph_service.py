import logging
from app.core.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)


def get_products_by_style(style_name: str, limit: int = 20):
    driver = Neo4jClient.get_driver()
    db_name = Neo4jClient.database_name

    query = """
    MATCH (p:Product)-[:HAS_STYLE]->(s:Style {style_name: $style_name})
    RETURN p.name_vi AS name
    LIMIT $limit
    """
    products = []
    try:
        with driver.session(database=db_name) as session:
            result = session.run(query, style_name=style_name, limit=limit)
            products = [record["name"] for record in result]
    except Exception as e:
        logger.error(f"Lỗi khi query Neo4j: {e}")
    return products

def get_outfit_pairing_logic(style_names: list[str], limit: int = 3) -> list[dict]:
    """
    [GraphRAG Step 1] Truy vấn Knowledge Graph để lấy bộ quy tắc phối đồ (Top & Bottom)
    chuẩn hóa theo Style. Đây là xương sống để LLM bám vào tạo query cho Vertex.
    """
    if not style_names:
        return []

    driver = Neo4jClient.get_driver()
    db_name = Neo4jClient.database_name

    # Sửa: MATCH với node Category thay vì ProductType và lấy rel.reason
    query = """
    MATCH (top:Category)-[:BELONGS_TO_STYLE]->(s:Style)
    WHERE s.style_name IN $style_names
    MATCH (top)-[rel:PAIRS_WELL_WITH]->(bottom:Category)
    RETURN top.name AS Top, bottom.name AS Bottom, s.style_name AS Style, rel.reason AS Reason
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
                    "Reason": record["Reason"]  # Trả về lý do để Reranker giải thích cho khách
                })
    except Exception as e:
        logger.error(f"Lỗi khi truy vấn Knowledge Graph (PAIRS_WELL_WITH): {e}")

    return pairs