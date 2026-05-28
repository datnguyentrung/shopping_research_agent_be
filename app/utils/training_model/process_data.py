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
INPUT_PATH = r'D:\Thực tập MB\Shopping_Research_Agent_V1_3\data\parquet_chunks'
OUTPUT_DIR = r'D:\Thực tập MB\Shopping_Research_Agent_V1_3\data\cleaned_data_hf'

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

    # 3. Cân bằng dữ liệu
    df_clean = dataset.to_pandas()
    df_clean = df_clean.drop_duplicates(subset=['search_query', 'category_id'])

    # Lọc MIN
    counts = df_clean['category_id'].value_counts()
    valid_cats = counts[counts >= MIN_SAMPLES_PER_CATEGORY].index
    df_clean = df_clean[df_clean['category_id'].isin(valid_cats)]

    # Cân bằng MAX (Sửa lại logic này để không bị lỗi index)
    # Cách này nhanh và an toàn hơn khi dùng group_keys=False
    df_final = (df_clean.groupby('category_id', group_keys=False)
                .apply(lambda x: x.sample(n=min(len(x), MAX_SAMPLES_PER_CATEGORY), random_state=42)))

    # 4. Lưu kết quả
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    final_dataset = Dataset.from_pandas(df_final.reset_index(drop=True))
    final_dataset.save_to_disk(OUTPUT_DIR)

    # 5. Lưu báo cáo
    stats = {
        "total_samples": len(df_final),
        "num_categories": int(df_final['category_id'].nunique())
    }
    with open(os.path.join(OUTPUT_DIR, "stats.json"), 'w') as f:
        json.dump(stats, f, indent=4)

    print(f"--- HOÀN TẤT: Dữ liệu sạch đã lưu tại {OUTPUT_DIR} ---")

if __name__ == "__main__":
    process_data()