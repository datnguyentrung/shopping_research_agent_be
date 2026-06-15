import json
import csv
import logging
import os
from typing import Any, Dict, Iterable, List

import pandas as pd
from google import genai
from google.genai import Client, types

from app.core.config import settings

# Logger module-level
logger = logging.getLogger(__name__)

CATEGORY_MISSING_PATH = r'D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data\category_missing.csv'
CLEANNED_TRAINING_DATA_PATH = r'D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data\cleaned_training_data.csv'
ADDITIONAL_TRAINING_DATA_PATH = r'D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data\additional_training_data.csv'
CATEGORY_CSV_PATH = r'D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data\category.csv'


def load_category_tree_for_augment(file_path):
    """Load category tree để lấy path và depth cho augmented records."""
    rows_by_id = {}
    with open(file_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            cid = row['id'].strip()
            rows_by_id[cid] = row

    def build_path(cid):
        parts = []
        current = cid
        while current and current in rows_by_id:
            parts.append(rows_by_id[current]['name'].strip())
            current = rows_by_id[current].get('parent_id', '').strip()
            if current == 'root':
                break
        return ' > '.join(reversed(parts))

    tree = {}
    for cid, row in rows_by_id.items():
        tree[cid] = {
            'depth': int(row.get('depth', 0)),
            'path': build_path(cid),
        }
    return tree


def _build_prompt(
    batch_cat_map: Dict[Any, str],
    batch_orig_map: Dict[Any, List[str]],
    batch_need_map: Dict[Any, int],
    target_per_category: int,
) -> str:
    """Tạo prompt cho 1 batch category với số lượng query cần thêm cho từng category.

    Parameters
    ----------
    batch_cat_map: dict
        Map category_id -> category_name cho batch hiện tại.
    batch_orig_map: dict
        Map category_id -> danh sách search_query gốc cho batch hiện tại.
    batch_need_map: dict
        Map category_id -> số lượng query *tối thiểu* cần sinh thêm để tiệm cận target.
    target_per_category: int
        Ngưỡng mong muốn số lượng mẫu / category (ví dụ 300).
    """

    prompt = f"""
    You are an expert in e-commerce search data.

    Below is a map of category IDs to their category names:
    {json.dumps(batch_cat_map, ensure_ascii=False)}

    Here are some existing search queries for these categories (use these ONLY to understand the context/style, do NOT copy them exactly):
    {json.dumps(batch_orig_map, ensure_ascii=False)}

    For each category_id above, here is how many additional queries are still missing to reach the target of {target_per_category} queries:
    {json.dumps(batch_need_map, ensure_ascii=False)}

    TASK:
    For EVERY category_id present in the map above, generate AT LEAST the number of *new* queries specified in the map of missing counts.
    The queries MUST be:
    - written in natural English, as users would type on Amazon/Shopee;
    - highly diverse and realistic;
    - not trivial rewrites of the existing queries;
    - covering a wide range of attributes like size, color, material, use cases, and styles.

    Return the result as JSON following exactly this schema:
    {{
      "results": [
        {{
          "category_id": <int>,
          "category_name": <string>,
          "queries": [<string>, ...]
        }},
        ...
      ]
    }}
    """
    return prompt
