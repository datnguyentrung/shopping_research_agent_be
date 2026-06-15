import json
import os

# Sử dụng đường dẫn tuyệt đối tĩnh (Hardcoded Absolute Path)
root_path = r"D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data"

# Mở file và đọc dữ liệu
# Lưu ý: Luôn dùng encoding='utf-8' để Python đọc đúng tiếng Việt có dấu
with open(os.path.join(root_path, "style_taxonomy.json"), 'r', encoding='utf-8') as file:
    STYLE_KEYWORD_MAPPING = json.load(file)

with open(os.path.join(root_path, "category_keyword_mapping.json"), 'r', encoding='utf-8') as file:
    CATEGORY_KEYWORD_MAPPING = json.load(file)