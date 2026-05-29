import sys
import os
import csv
import json

# Thêm thư mục gốc vào path bằng đường dẫn động (dynamic path)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(BASE_DIR)

from app.core.config.data import CATEGORY_KEYWORD_MAPPING
from app.core.config.data import STYLE_KEYWORD_MAPPING
from app.core.neo4j_client import Neo4jClient

CATEGORY_CSV_PATH = os.path.join(BASE_DIR, "data", "category.csv")
OUTFIT_RULES_JSON_PATH = os.path.join(BASE_DIR, "data", "outfit_rules_generated.json")


def get_style_for_product(name_vi: str) -> str:
    for style, keywords in STYLE_KEYWORD_MAPPING.items():
        if any(kw in name_vi.lower() for kw in keywords):
            return style
    return "other"


def get_category_type_for_product(name_vi: str) -> str:
    name_lower = name_vi.lower()
    for cat, keywords in CATEGORY_KEYWORD_MAPPING.items():
        if any(kw in name_lower for kw in keywords):
            return cat
    return "other"


def setup_indexes(tx):
    """Hàm tự động tạo Index và Ràng buộc duy nhất (Unique Constraint)"""
    tx.run("CREATE CONSTRAINT product_id_unique IF NOT EXISTS FOR (p:Product) REQUIRE p.id IS UNIQUE")
    tx.run("CREATE INDEX product_name_index IF NOT EXISTS FOR (p:Product) ON (p.name_vi)")
    tx.run("CREATE INDEX category_name_index IF NOT EXISTS FOR (c:Category) ON (c.name)")
    tx.run("CREATE INDEX style_name_index IF NOT EXISTS FOR (s:Style) ON (s.style_name)")


def sync_data(tx, categories_data):
    for style_name in STYLE_KEYWORD_MAPPING.keys():
        tx.run("MERGE (s:Style {style_name: $name})", name=style_name)
    tx.run("MERGE (s:Style {style_name: 'other'})")

    for cat_name in CATEGORY_KEYWORD_MAPPING.keys():
        tx.run("MERGE (c:Category {name: $name})", name=cat_name)
    tx.run("MERGE (c:Category {name: 'other'})")

    query = """
    UNWIND $batch AS item
    MERGE (p:Product {id: item.id})
    SET p.name_vi = item.name_vi
    WITH p, item
    MATCH (c:Category {name: item.type})
    MATCH (s:Style {style_name: item.style})
    MERGE (p)-[:BELONGS_TO]->(c)
    MERGE (p)-[:HAS_STYLE]->(s)
    """
    tx.run(query, batch=categories_data)


def seed_outfit_rules_from_json(tx, json_path: str):
    """Đọc JSON từ LLM và nạp quy luật phối đồ vào Graph"""
    if not os.path.exists(json_path):
        print(f"⚠️ Không tìm thấy file {json_path}.")
        return

    with open(json_path, 'r', encoding='utf-8') as f:
        rules = json.load(f)

    # Nạp quy tắc phối đồ, liên kết Node Category thay vì ProductType
    query = """
    UNWIND $rules AS rule
    MERGE (s:Style {style_name: rule.style})

    MERGE (top:Category {name: rule.top})
    MERGE (bottom:Category {name: rule.bottom})

    MERGE (top)-[:BELONGS_TO_STYLE]->(s)
    MERGE (bottom)-[:BELONGS_TO_STYLE]->(s)

    MERGE (top)-[rel:PAIRS_WELL_WITH]->(bottom)
    SET rel.reason = rule.reason
    """
    tx.run(query, rules=rules)
    print(f"✅ Đã nạp thành công {len(rules)} quy tắc phối đồ thông minh vào Knowledge Graph!")


def load_data_from_csv(file_path: str):
    processed_data = []
    with open(file_path, mode='r', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        for row in reader:
            product_id = row.get("id", "").strip()
            name_vi = row.get("name_vi", "").strip()

            if product_id and name_vi:
                processed_data.append({
                    "id": product_id,
                    "name_vi": name_vi,
                    "type": get_category_type_for_product(name_vi),
                    "style": get_style_for_product(name_vi)
                })
    return processed_data


def main():
    print(f"Đang đọc dữ liệu từ CSV: {CATEGORY_CSV_PATH}")
    if not os.path.exists(CATEGORY_CSV_PATH):
        print(f"❌ Lỗi: Không tìm thấy file tại {CATEGORY_CSV_PATH}")
        return

    categories_data = load_data_from_csv(CATEGORY_CSV_PATH)
    print(f"Đã xử lý xong {len(categories_data)} sản phẩm.")

    driver = Neo4jClient.get_driver()
    try:
        with driver.session() as session:
            print("Đang cấu hình Index và Constraint...")
            session.execute_write(setup_indexes)

            print("Bắt đầu đẩy dữ liệu lên Neo4j (Batching 2000/lô)...")
            batch_size = 2000
            for i in range(0, len(categories_data), batch_size):
                batch = categories_data[i:i + batch_size]
                session.execute_write(sync_data, batch)
                print(f"  -> Đã đồng bộ {min(i + batch_size, len(categories_data))} / {len(categories_data)} sản phẩm.")

            print("Bắt đầu nạp Tri thức phối đồ (Outfit Rules)...")
            session.execute_write(seed_outfit_rules_from_json, OUTFIT_RULES_JSON_PATH)

        print("🎉 Đồng bộ dữ liệu hoàn tất thành công!")
    except Exception as e:
        print(f"❌ Đã xảy ra lỗi khi đồng bộ Neo4j: {e}")
    finally:
        Neo4jClient.close_driver()


if __name__ == "__main__":
    main()