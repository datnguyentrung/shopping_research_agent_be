"""
config_loader.py
================
Tải cấu hình từ các file JSON trong thư mục config/.
Tất cả dictionary (SYNONYMS, STOP_WORDS, GENERIC_CATEGORIES, ...)
được tách riêng khỏi code logic để dễ maintain và scale.
"""

import json
import os

CONFIG_DIR = os.path.join(os.path.dirname(__file__), "config")


def load_json_config(filename: str) -> dict:
    """Đọc file JSON từ thư mục config/"""
    filepath = os.path.join(CONFIG_DIR, filename)
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"Config file not found: {filepath}")
    with open(filepath, 'r', encoding='utf-8') as f:
        return json.load(f)


def load_synonyms() -> dict:
    """Load category-level synonyms (SYNONYMS dict)"""
    return load_json_config("synonyms.json")


def load_pipeline_config() -> dict:
    """Load pipeline configuration (thresholds, params, word lists)"""
    return load_json_config("pipeline_config.json")


def load_word_synonyms() -> dict:
    """Load word-level synonyms cho data augmentation"""
    return load_json_config("category_synonym_dict.json")


def load_stop_words() -> set:
    """Load stop words set"""
    return set(load_pipeline_config()["stop_words"])


def load_generic_clothing_words() -> set:
    """Load generic clothing words set"""
    return set(load_pipeline_config()["generic_clothing_words"])


def load_generic_categories() -> set:
    """Load generic categories set"""
    return set(load_pipeline_config()["generic_categories"])
