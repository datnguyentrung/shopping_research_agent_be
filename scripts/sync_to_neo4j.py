import sys
import os
import csv
import json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(BASE_DIR)

from app.core.config.data import CATEGORY_KEYWORD_MAPPING
from app.core.config.data import STYLE_KEYWORD_MAPPING
from app.core.neo4j_client import Neo4jClient

CATEGORY_CSV_PATH = os.path.join(BASE_DIR, "data", "category.csv")
OUTFIT_RULES_JSON_PATH = os.path.join(BASE_DIR, "data", "outfit_rules_generated.json")


def _get_neo4j_session(driver):
    """Tạo session Neo4j với database name đúng (đồng nhất với graph_tracking_service)."""
    db_name = Neo4jClient.database_name
    if db_name:
        return driver.session(database=db_name)
    return driver.session()


def get_style_for_category(name_vi: str) -> str:
    for style, keywords in STYLE_KEYWORD_MAPPING.items():
        if any(kw in name_vi.lower() for kw in keywords):
            return style
    return "other"


def get_macro_category(name_vi: str) -> str:
    name_lower = name_vi.lower()
    for cat, keywords in CATEGORY_KEYWORD_MAPPING.items():
        if any(kw in name_lower for kw in keywords):
            return cat
    return "other"


def setup_indexes(tx):
    """
    Tạo Index cho cấu trúc TÊN LABEL MỚI.
    - Category: 2329 danh mục chi tiết (Áo thun, Quần âu...)
    - MacroCategory: Nhóm lớn (Upper-body, Lower-body...)
    """
    tx.run("CREATE CONSTRAINT category_id_unique IF NOT EXISTS FOR (c:Category) REQUIRE c.id IS UNIQUE")
    tx.run("CREATE INDEX category_name_vi_index IF NOT EXISTS FOR (c:Category) ON (c.name_vi)")
    tx.run("CREATE FULLTEXT INDEX category_name_ft IF NOT EXISTS FOR (c:Category) ON EACH [c.name_vi]")
    tx.run("CREATE INDEX macro_cat_name_index IF NOT EXISTS FOR (m:MacroCategory) ON (m.name)")
    tx.run("CREATE INDEX style_name_index IF NOT EXISTS FOR (s:Style) ON (s.style_name)")
    tx.run("CREATE INDEX user_id_index IF NOT EXISTS FOR (u:User) ON (u.id)")


def sync_data(tx, categories_data):
    # 1. Khởi tạo 9 Style tĩnh ban đầu
    for style_name in STYLE_KEYWORD_MAPPING.keys():
        tx.run("MERGE (s:Style {style_name: $name})", name=style_name)
    tx.run("MERGE (s:Style {style_name: 'other'})")

    # 2. Khởi tạo MacroCategory (Upper-body, Lower-body...)
    for macro_name in CATEGORY_KEYWORD_MAPPING.keys():
        tx.run("MERGE (m:MacroCategory {name: $name})", name=macro_name)
    tx.run("MERGE (m:MacroCategory {name: 'other'})")

    # 3. Import 2329 node chi tiết dưới nhãn "Category"
    query = """
    UNWIND $batch AS item
    MERGE (c:Category {id: item.id})
    SET c.name_vi = item.name_vi
    WITH c, item

    MATCH (m:MacroCategory {name: item.macro})
    MATCH (s:Style {style_name: item.style})

    MERGE (c)-[:BELONGS_TO_MACRO]->(m)
    MERGE (c)-[:HAS_DEFAULT_STYLE]->(s)
    """
    tx.run(query, batch=categories_data)


def seed_outfit_rules_from_json(tx, json_path: str):
    if not os.path.exists(json_path):
        print(f"[!] Khong tim thay file {json_path}.")
        return

    with open(json_path, 'r', encoding='utf-8') as f:
        rules = json.load(f)

    # 1. Dùng MATCH cho Category để neo vào 2329 node CÓ SẴN (Không tạo node rác)
    # 2. Vẫn dùng MERGE cho Style để nạp thêm 35+ style mới do AI sáng tạo ra
    query = """
    UNWIND $rules AS rule
    MERGE (s:Style {style_name: rule.style})
    WITH rule, s

    MATCH (top:Category {name_vi: rule.top})
    MATCH (bottom:Category {name_vi: rule.bottom})

    MERGE (top)-[:BELONGS_TO_STYLE]->(s)
    MERGE (bottom)-[:BELONGS_TO_STYLE]->(s)

    MERGE (top)-[rel:PAIRS_WELL_WITH]->(bottom)
    SET rel.reason = rule.reason
    """
    # Nếu trong JSON có tên nào sai lệch với 2329 tên trong CSV, lệnh MATCH sẽ tự động bỏ qua cạnh đó thay vì sinh node rác.
    tx.run(query, rules=rules)
    print(f"[OK] Da nap thanh cong quy tac phoi do thong minh vao Knowledge Graph!")


def load_data_from_csv(file_path: str):
    processed_data = []
    with open(file_path, mode='r', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        for row in reader:
            cat_id = row.get("id", "").strip()
            name_vi = row.get("name_vi", "").strip()

            if cat_id and name_vi:
                processed_data.append({
                    "id": cat_id,
                    "name_vi": name_vi,
                    "macro": get_macro_category(name_vi),
                    "style": get_style_for_category(name_vi)
                })
    return processed_data


def main():
    if not os.path.exists(CATEGORY_CSV_PATH):
        print("[LOI] Khong tim thay file CSV")
        return

    categories_data = load_data_from_csv(CATEGORY_CSV_PATH)
    print(f"Da nap {len(categories_data)} dong hop le tu CSV.")

    driver = Neo4jClient.get_driver()
    try:
        with _get_neo4j_session(driver) as session:
            print("Dang cau hinh Index...")
            session.execute_write(setup_indexes)

            print("Bat dau nap 2329 Category...")
            batch_size = 2000
            for i in range(0, len(categories_data), batch_size):
                batch = categories_data[i:i + batch_size]
                session.execute_write(sync_data, batch)

            print("Bat dau noi quy luat phoi do (Rules)...")
            session.execute_write(seed_outfit_rules_from_json, OUTFIT_RULES_JSON_PATH)

        print("[OK] Hoan tat dong bo du lieu Neo4j!")
    except Exception as e:
        print(f"[LOI] {e}")
    finally:
        Neo4jClient.close_driver()


if __name__ == "__main__":
    main()
