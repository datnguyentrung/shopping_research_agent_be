"""
process_data_v2.py
==================
Quy trình xử lý dữ liệu chuyên sâu cho Shopping Research Agent.
Đảm bảo tính toàn vẹn, cân bằng và tối ưu cho training (HuggingFace Dataset).
"""

import os
import pandas as pd
import re
import glob
import unicodedata
import json
from tqdm import tqdm
from datasets import Dataset, load_dataset

# CẤU HÌNH ĐẦU VÀO/RA
INPUT_PATH = r'D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data\parquet_chunks'
OUTPUT_DIR = r'D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data\cleaned_data_hf'

# CẤU HÌNH THAM SỐ LỌC
MAX_SAMPLES_PER_CATEGORY = 1_000
MIN_SAMPLES_PER_CATEGORY = 500
MIN_ALPHA_RATIO = 0.5

# 1. HÀM LÀM SẠCH VÀ VALIDATE
def clean_query(text: str) -> str:
    if not isinstance(text, str): return ""
    text = unicodedata.normalize('NFKC', text)
    # Loại bỏ các noise phổ biến
    text = re.sub(r'<[^>]+>|https?://\S+|www\.\S+|\S+@\S+\.\S+', ' ', text)
    # Loại bỏ ký tự lặp quá nhiều
    text = re.sub(r'(.)\1{3,}', r'\1', text)
    # Giữ lại chữ, số, dấu gạch nối, phẩy, chấm
    text = re.sub(r'[^\w\s\-\'\,\.]', ' ', text)
    return re.sub(r'\s{2,}', ' ', text).strip()

def is_valid_query(row: dict) -> bool:
    text = row['search_query']
    if not text or len(text.split()) < 1: return False
    # Kiểm tra mật độ ký tự chữ
    alpha_chars = sum(c.isalpha() for c in text)
    if (alpha_chars / len(text)) < MIN_ALPHA_RATIO: return False
    # Loại bỏ query toàn từ trùng lặp
    words = text.lower().split()
    if len(set(words)) == 1: return False
    return True

# 2. QUY TRÌNH CHÍNH
def process_data():
    print(f"--- BẮT ĐẦU: Đọc dữ liệu từ {INPUT_PATH} ---")

    # 1. Load bằng Dataset (tối ưu memory)
    dataset = load_dataset("parquet", data_dir=INPUT_PATH, split="train")
    dataset = dataset.filter(lambda x: x['search_query'] is not None and x['category_id'] is not None,
                             num_proc=os.cpu_count())

    print(f"--- Đã load: {len(dataset):,} mẫu ---")

    # 2. Clean & Filter
    dataset = dataset.map(lambda x: {"search_query": clean_query(x["search_query"])}, num_proc=os.cpu_count())
    dataset = dataset.filter(is_valid_query, num_proc=os.cpu_count())

    # 3. Loại bỏ trùng lặp bằng Datasets (nhanh hơn Pandas rất nhiều)
    print("--- Đang loại bỏ trùng lặp ---")

    # Tạo set để tracking (chạy trên 1 luồng nhưng rất nhẹ do chỉ so sánh Hash)
    seen = set()

    def is_unique(example):
        # Kết hợp chuỗi và ID để tạo khóa duy nhất
        key = f"{example['search_query']}|{example['category_id']}"
        if key in seen:
            return False
        seen.add(key)
        return True

    dataset = dataset.filter(is_unique)

    # 4. Cân bằng dữ liệu (Lọc MIN và Lấy MAX mẫu)
    print("--- Đang cân bằng dữ liệu (Lọc MIN, Cắt MAX) ---")

    # TRÍCH XUẤT TRỰC TIẾP CỘT SANG PANDAS (Mất vài giây)
    print("   [1/3] Đang thống kê danh mục bằng Pandas...")

    # Ép HuggingFace chuyển đổi trực tiếp định dạng Arrow sang Pandas DataFrame cho 1 cột
    df_id = dataset.select_columns(["category_id"]).to_pandas()

    # Đếm số lượng mẫu của từng danh mục
    cat_counts = df_id["category_id"].value_counts()

    # Tìm các danh mục hợp lệ (>= MIN)
    valid_cats = set(cat_counts[cat_counts >= MIN_SAMPLES_PER_CATEGORY].index)
    print(f"   [2/3] Tìm thấy {len(valid_cats):,} danh mục thỏa mãn điều kiện MIN.")

    # Lấy ra danh sách các chỉ mục (indices) được giữ lại thỏa mãn cả MIN và MAX
    print("   [3/3] Đang tính toán ma trận Index tối ưu...")

    # Lọc các dòng thuộc danh mục hợp lệ
    df_filtered = df_id[df_id["category_id"].isin(valid_cats)]

    # Mỗi nhóm (category_id) chỉ lấy tối đa MAX_SAMPLES_PER_CATEGORY dòng đầu tiên
    df_balanced = df_filtered.groupby("category_id").head(MAX_SAMPLES_PER_CATEGORY)

    # Lấy ra danh sách các vị trí dòng (Index) cần giữ lại
    keep_indices = df_balanced.index.tolist()

    # Áp dụng chọn lọc hàng loạt bằng HuggingFace (Chạy mất < 1 giây)
    print(f"   --> Đang trích xuất {len(keep_indices):,} mẫu đã cân bằng...")
    dataset = dataset.select(keep_indices)

    dataset = dataset.shuffle(seed=42)  # Xáo trộn ngẫu nhiên sau khi cân bằng

    # 5. Lưu kết quả
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    dataset.save_to_disk(OUTPUT_DIR)

    # 6. Báo cáo
    stats = {
        "total_samples": len(dataset),
        "num_categories": len(valid_cats),
    }

    if 'category_depth' in dataset.column_names:
        print("--- Đang thống kê phân phối độ sâu danh mục ---")
        df_depth = dataset.select_columns(["category_depth"]).to_pandas()
        depth_counts = df_depth["category_depth"].value_counts().to_dict()
        stats["depth_distribution"] = {str(k): int(v) for k, v in sorted(depth_counts.items())}

    if 'category_path' in dataset.column_names:
        stats["has_category_path"] = True

    with open(os.path.join(OUTPUT_DIR, "stats.json"), 'w') as f:
        json.dump(stats, f, indent=4)

    print(f"--- HOÀN TẤT: Đã lọc xong {len(dataset):,} dòng sạch. Lưu tại {OUTPUT_DIR} ---")

if __name__ == "__main__":
    process_data()