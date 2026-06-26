import json
import os

# Đường dẫn tới thư mục data/ tính từ file này (app/core/config/)
_DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "..", "data")
DATA_DIR = os.path.normpath(_DATA_DIR)

# Mở file và đọc dữ liệu
# Lưu ý: Luôn dùng encoding='utf-8' để Python đọc đúng tiếng Việt có dấu
with open(os.path.join(DATA_DIR, "style_taxonomy.json"), 'r', encoding='utf-8') as file:
    STYLE_KEYWORD_MAPPING = json.load(file)

with open(os.path.join(DATA_DIR, "category_keyword_mapping.json"), 'r', encoding='utf-8') as file:
    CATEGORY_KEYWORD_MAPPING = json.load(file)