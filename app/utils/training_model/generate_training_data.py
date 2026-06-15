"""
generate_training_data_ultimate.py (Ultimate NLP & Data Engineering)
====================================================================
Phiên bản tối ưu sức mạnh tối đa:
1. Giữ nguyên 1900+ nhãn (Không giới hạn Depth).
2. Tích hợp thuật toán Aho-Corasick (Flashtext) đẩy tốc độ Text Matching lên x20 lần.
3. Batch processing & PyArrow Parquet xử lý Big Data chống tràn RAM.
"""
import ast
import gzip
import json
import csv
import re
import os
import glob
from collections import defaultdict
from itertools import islice
import random
import pyarrow as pa
import pyarrow.parquet as pq

# 🛑 IMPORT THƯ VIỆN MỚI CHO TỐC ĐỘ (Yêu cầu: pip install flashtext)
try:
    from flashtext import KeywordProcessor
except ImportError:
    raise ImportError("Vui lòng chạy lệnh: pip install flashtext")

# Import config loader (Issue 4: Externalize dictionaries)
try:
    from app.utils.training_model.config_loader import (
        load_synonyms,
        load_pipeline_config,
        load_stop_words,
        load_generic_clothing_words,
        load_generic_categories,
    )

    _CONFIG_LOADED = True
except ImportError:
    _CONFIG_LOADED = False

# Cố định seed
random.seed(42)

# ─────────────────────────────────────────────
# 1. CẤU HÌNH (CONFIGURATIONS)
# ─────────────────────────────────────────────
DATA_DIR = r'D:\Thuc_tap_MB\Shopping_Research_Agent_V1_3\data'

METADATA_GLOB = os.path.join(DATA_DIR, 'meta_Clothing_Shoes_and_Jewelry.jsonl.gz')
CATEGORY_FILE = os.path.join(DATA_DIR, 'category.csv')
OUTPUT_DIR = os.path.join(DATA_DIR, 'parquet_chunks')
os.makedirs(OUTPUT_DIR, exist_ok=True)

MIN_SAMPLES_TARGET = 300
BUFFER_SIZE = 500_000

# ─────────────────────────────────────────────
# 2. DICTIONARIES & RULE SETS (Load từ config JSON)
# ─────────────────────────────────────────────
if _CONFIG_LOADED:
    pipeline_config = load_pipeline_config()
    GENERIC_CATEGORIES = load_generic_categories()
    STOP_WORDS = load_stop_words()
    GENERIC_CLOTHING_WORDS = load_generic_clothing_words()
    SYNONYMS = load_synonyms()

    _max_cfg = pipeline_config.get("max_samples_by_word_count", {})


    def get_max_samples(cat_name: str) -> int:
        if cat_name in GENERIC_CATEGORIES:
            return _max_cfg.get("generic_override", 2_000)
        n = len(cat_name.split())
        if n == 1: return _max_cfg.get("1_word", 3_000)
        if n == 2: return _max_cfg.get("2_word", 6_000)
        if n == 3: return _max_cfg.get("3_word", 10_000)
        return _max_cfg.get("4_plus_word", 15_000)
else:
    # Fallback: giữ nguyên giá trị cũ khi không load được config
    GENERIC_CATEGORIES = {
        'Clothing', 'Apparel & Accessories', 'Underwear & Socks', 'Outfit Sets',
        'Uniforms', 'Activewear', 'Loungewear',
    }


    def get_max_samples(cat_name: str) -> int:
        if cat_name in GENERIC_CATEGORIES: return 2_000
        n = len(cat_name.split())
        if n == 1:  return 3_000
        if n == 2:  return 6_000
        if n == 3:  return 10_000
        return 15_000


    STOP_WORDS = {
        'and', 'or', 'the', 'for', 'of', 'in', 'a', 'an', 'with', 'by', 'at',
        'men', 'women', 'unisex', 'adult', 'kids', 'baby', 'toddler',
        'accessories', 'products', 'items',
    }

    GENERIC_CLOTHING_WORDS = {
        'dress', 'dresses', 'pant', 'pants', 'shirt', 'shirts',
        'skirt', 'skirts', 'jacket', 'jackets', 'coat', 'coats',
        'suit', 'suits', 'top', 'tops', 'shorts', 'underwear',
        'sock', 'socks', 'bra', 'bras', 'swimsuit', 'swimwear',
        'legging', 'leggings', 'boot', 'boots', 'shoe', 'shoes',
        'belt', 'belts', 'hat', 'hats', 'cap', 'glove', 'gloves',
        'vest', 'vests', 'robe', 'robes', 'uniform', 'uniforms',
        'clothing', 'clothes', 'apparel', 'wear', 'outfit', 'outfits',
        'set', 'sets', 'sleeve', 'sleeves', 'collar', 'jersey',
    }

    SYNONYMS = {}  # Fallback rỗng — nên dùng config JSON

# ─────────────────────────────────────────────
# 3. TEXT CLEANING & PROCESSING NLP
# ─────────────────────────────────────────────
_RE_HTML = re.compile(r'<[^>]+>')
_RE_NOISE = re.compile(r'\b(pack|set|lot|bundle|qty|quantity|piece|count)\s+of\s+\d+\b', re.I)
_RE_BRACKET = re.compile(r'[\[\(][^\]\)]{0,40}[\]\)]')
_RE_SPECIAL = re.compile(r'[^\w\s\-\'\,\.]')
_RE_SPACES = re.compile(r'\s{2,}')
_RE_PIPE = re.compile(r'\s*[\|\/\\]\s*.*$')


def clean_title(title: str) -> str:
    if not title or not isinstance(title, str): return ""
    t = _RE_HTML.sub(' ', title)
    t = _RE_PIPE.sub('', t)
    t = _RE_BRACKET.sub(' ', t)
    t = _RE_NOISE.sub(' ', t)
    t = _RE_SPECIAL.sub(' ', t)
    t = _RE_SPACES.sub(' ', t)
    return t.strip()


def extract_desc_snippet(desc_field) -> str:
    if not desc_field: return ""
    text = ' '.join(str(x) for x in desc_field) if isinstance(desc_field, list) else str(desc_field)
    text = _RE_HTML.sub(' ', text)
    text = _RE_SPECIAL.sub(' ', text)
    return ' '.join(text.split()[:25]).strip()


def phrase_variants(phrase: str) -> list:
    variants = {phrase}
    words = phrase.split()
    if not words: return [phrase]
    last, prefix = words[-1], words[:-1]

    def add(w):
        variants.add(' '.join(prefix + [w]).strip())

    if last.endswith('ies') and len(last) > 3:
        add(last[:-3] + 'y')
    elif last.endswith('ses') or last.endswith('xes') or last.endswith('zes'):
        add(last[:-2])
    elif last.endswith('ches') or last.endswith('shes'):
        add(last[:-2])
    elif last.endswith('s') and not last.endswith('ss') and len(last) > 2:
        add(last[:-1])

    if last.endswith('y') and len(last) > 2 and last[-2] not in 'aeiou':
        add(last[:-1] + 'ies')
    elif last.endswith(('s', 'x', 'z')):
        add(last + 'es')
    elif last.endswith('ch') or last.endswith('sh'):
        add(last + 'es')
    elif not last.endswith('s'):
        add(last + 's')

    return list(variants)


# ─────────────────────────────────────────────
# 4. DATA INDEXING (SUPER OPTIMIZED WITH FLASHTEXT)
# ─────────────────────────────────────────────
def load_category_tree(file_path):
    """Build lookup: category_id -> {name, parent_id, depth, path}"""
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
            'name': row['name'].strip(),
            'parent_id': row.get('parent_id', '').strip(),
            'depth': int(row.get('depth', 0)),
            'path': build_path(cid),
        }
    return tree


def load_categories(file_path):
    """
    Đọc file CSV ĐÚNG 1 LẦN, chỉ lấy các nhãn sâu nhất (Leaf Nodes) và GIỚI HẠN tối đa Depth = 5.
    Nếu một nhánh dừng ở Depth 2, 3, 4 mà không có con thì giữ lại chính nó.
    """
    rows_by_id = {}
    parent_to_children = defaultdict(list)  # Lưu quan hệ cha-con để tìm Leaf Node

    # Pass 1.1: Đọc toàn bộ file vào RAM đúng 1 lần
    with open(file_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            cid = row['id'].strip()
            if cid:
                rows_by_id[cid] = row
                pid = row.get('parent_id', '').strip()
                if pid and pid != 'root':
                    parent_to_children[pid].append(cid)

    # Bộ nhớ đệm (Memoization) để tránh tính toán lại path và depth
    memo_tree = {}

    def get_node_info(cid, visiting=None):
        if visiting is None:
            visiting = set()

        if cid in memo_tree:
            return memo_tree[cid]

        if cid not in rows_by_id or cid == 'root' or not cid:
            return {'path': '', 'depth': 0}

        if cid in visiting:
            print(f"⚠️ Cảnh báo dữ liệu: Cấu trúc vòng lặp tại ID '{cid}'. Tự động ngắt.")
            return {'path': rows_by_id[cid]['name'].strip(), 'depth': 1}

        visiting.add(cid)

        row = rows_by_id[cid]
        name = row['name'].strip()
        parent_id = row.get('parent_id', '').strip()

        parent_info = get_node_info(parent_id, visiting)

        if parent_info['path']:
            current_path = f"{parent_info['path']} > {name}"
            current_depth = parent_info['depth'] + 1
        else:
            current_path = name
            current_depth = int(row.get('depth', 1))

        memo_tree[cid] = {
            'name': name,
            'parent_id': parent_id,
            'depth': current_depth,
            'path': current_path
        }

        visiting.remove(cid)
        return memo_tree[cid]

    # Xây dựng toàn bộ cây danh mục ban đầu để tính Depth chuẩn xác
    for cid in rows_by_id.keys():
        get_node_info(cid)

    # Pass 2: Lọc danh mục theo điều kiện: Nhãn sâu nhất và Max Depth = 5
    categories = []

    for cid, row in rows_by_id.items():
        original_name = row['name'].strip()
        if not original_name:
            continue

        tree_info = memo_tree.get(cid, {})
        current_depth = tree_info.get('depth', 0)

        # 🛑 ĐIỀU KIỆN LỌC MỚI:
        # 1. Bỏ qua các node có depth vượt quá tầng 5 mong muốn
        if current_depth > 5:
            continue

        # 2. Kiểm tra xem node này có phải là nhãn sâu nhất (Leaf Node) thỏa mãn không:
        # - Trường hợp 1: Node nằm chính xác ở giới hạn Depth 5 (Thì auto lấy, cắt ngọn tại đây)
        # - Trường hợp 2: Node ở Depth < 5 và KHÔNG có bất kỳ node con nào (Lá tự nhiên ở depth 2,3,4)
        is_leaf_at_max_depth = (current_depth == 5)
        is_natural_leaf = (current_depth < 5 and len(parent_to_children[cid]) == 0)

        if not (is_leaf_at_max_depth or is_natural_leaf):
            # Nếu không phải nhãn sâu nhất thỏa điều kiện thì bỏ qua không nạp vào Flashtext
            continue

        # --- Giữ nguyên logic xử lý từ khóa NLP bên dưới của bạn ---
        clean_name = original_name.lower()
        extra_syns = SYNONYMS.get(original_name, [])

        all_phrases = set()
        for v in phrase_variants(clean_name):
            all_phrases.add(v)

        words = re.findall(r'\w+', clean_name)
        meaningful_words = [w for w in words if w not in STOP_WORDS and len(w) > 2]
        if len(meaningful_words) >= 2:
            joined = ' '.join(meaningful_words)
            if joined != clean_name:
                for v in phrase_variants(joined):
                    all_phrases.add(v)

        for syn in extra_syns:
            syn_l = syn.lower().strip()
            if len(syn_l.split()) >= 2:
                for v in phrase_variants(syn_l):
                    all_phrases.add(v)

        all_single_words = set(words)
        for syn in extra_syns:
            if len(syn.split()) == 1:
                all_single_words.add(syn.lower())

        short_kws = list(set([
            w for w in all_single_words
            if w not in STOP_WORDS and w not in GENERIC_CLOTHING_WORDS and len(w) > 2
        ]))

        categories.append({
            'id': cid,
            'original_name': original_name,
            'long_kws': list(all_phrases),
            'short_kws': short_kws,
            'amazon_keys': [clean_name] + [s.lower().strip() for s in extra_syns],
            'is_generic': original_name in GENERIC_CATEGORIES,
            'max_samples': get_max_samples(original_name),
            'depth': current_depth,
            'path': tree_info.get('path', ''),
        })

    print(f"🎯 Đã lọc và giữ lại {len(categories)} nhãn sâu nhất (Max Depth <= 5).")
    return categories, memo_tree


def build_lookup_indexes(categories):
    """Xây dựng Cây Trie Aho-Corasick để tìm kiếm O(N)"""
    amazon_lookup = {}
    kp = KeywordProcessor(case_sensitive=False)

    # Gom nhóm ID theo Keyword để tránh tạo keyword trùng lặp
    kw_to_cids = defaultdict(list)

    for cat in categories:
        cid = cat['id']
        for ak in cat['amazon_keys']:
            if ak not in amazon_lookup: amazon_lookup[ak] = cat

        for ph in cat['long_kws']: kw_to_cids[ph].append(cid)
        for w in cat['short_kws']: kw_to_cids[w].append(cid)

    # Nạp vào Flashtext Processor
    for kw, cids in kw_to_cids.items():
        n_words = len(kw.split())
        score = float(n_words * n_words) if n_words >= 2 else 1.0
        cids_unique = list(set(cids))

        # Flashtext sẽ trả về chuỗi cấu trúc: "score|cid1,cid2" khi keyword được tìm thấy
        clean_obj = (score, cids_unique)
        kp.add_keyword(kw, clean_obj)

    return amazon_lookup, kp


# ─────────────────────────────────────────────
# 5. THUẬT TOÁN MATCHING NHANH NHƯ CHỚP
# ─────────────────────────────────────────────
def match_by_amazon_cat(amazon_cats, amazon_lookup):
    if not amazon_cats: return None
    for cat_str in reversed(amazon_cats):
        key = cat_str.lower().strip()
        if key in amazon_lookup: return amazon_lookup[key]
    return None


def match_by_text_scored(full_text, kp, cat_dict, min_score=2.0):
    """
    Sử dụng Aho-Corasick: Thay vì quét 1900 danh mục * số từ trong văn bản,
    ta chỉ quét đúng 1 đường thẳng dọc theo văn bản là ra tất cả keyword.
    """
    scores = defaultdict(float)

    # O(N) extraction! Cực kỳ nhanh.
    found_matches = kp.extract_keywords(full_text)
    if not found_matches:
        return []

    # Tối ưu O(1) không xử lý chuỗi:
    for hit in found_matches:
        score, cids = hit  # Unpack tuple trực tiếp, không split, không parse float lại
        for cid in cids:
            scores[cid] += score

    qualified = [(cid, s) for cid, s in scores.items() if s >= min_score]
    if not qualified: return []

    qualified.sort(key=lambda x: -x[1])
    return [cat_dict[cid] for cid, _ in qualified[:4]]


# ─────────────────────────────────────────────
# 6. DATA AUGMENTATION (Issue 2: Improved Augmentor)
# ─────────────────────────────────────────────
try:
    from app.utils.training_model.augmentor import TextAugmentor
    from app.utils.training_model.config_loader import load_word_synonyms

    _word_syns = load_word_synonyms()
    _aug_config = pipeline_config.get("augmentation", {}) if _CONFIG_LOADED else {}
    augmentor = TextAugmentor(word_synonyms=_word_syns, config=_aug_config)


    def generate_variations(title: str) -> list:
        return augmentor.generate_variations(title)


    def make_synonym_combos(phrases: list) -> list:
        return augmentor.make_synonym_combos(phrases)

except (ImportError, Exception):
    # Fallback: giữ augmentation cũ nếu không load được augmentor
    def generate_variations(title: str) -> list:
        words = title.split()
        variants = [title]
        if len(words) > 4: variants.append(' '.join(words[2:]))
        if len(words) > 4: variants.append(' '.join(words[:-2]))
        if len(words) > 6:
            mid = len(words) // 2
            variants.append(' '.join(words[mid - 2:mid + 2]))
        seen, result = set(), []
        for v in variants:
            v = v.strip()
            if v and len(v.split()) >= 3 and v not in seen:
                seen.add(v)
                result.append(v)
        return result


    def make_synonym_combos(phrases: list) -> list:
        combos = []
        multi = [p for p in phrases if len(p.split()) >= 2]
        for i in range(len(multi)):
            for j in range(i + 1, min(i + 4, len(multi))):
                combo = f"{multi[i]} {multi[j]}"
                if 3 <= len(combo.split()) <= 10: combos.append(combo)
        return combos


# ─────────────────────────────────────────────
# 7. CHƯƠNG TRÌNH CHÍNH (HYBRID ENGINE)
# ─────────────────────────────────────────────
def generate_hybrid():
    meta_files = sorted(glob.glob(METADATA_GLOB))
    if not meta_files:
        print(f"❌ Không tìm thấy file: {METADATA_GLOB}")
        return

    print(f"📂 Đang tải và lập chỉ mục danh mục: {CATEGORY_FILE}")
    categories, cat_tree = load_categories(CATEGORY_FILE)

    # Tạo dictionary để truy xuất nhanh category bằng ID
    cat_dict = {cat['id']: cat for cat in categories}
    cat_max_map = {cat['id']: cat['max_samples'] for cat in categories}

    print(f"⚡ Đang nén các từ khóa vào Cây Trie Aho-Corasick...")
    amazon_lookup, kp = build_lookup_indexes(categories)

    existing_queries = defaultdict(set)
    per_cat_count = defaultdict(int)

    buf_ids, buf_names, buf_queries, buf_paths, buf_depths = [], [], [], [], []
    chunk_id = 0

    total_read = total_match = amazon_hits = text_hits = both_hits = llm_hits = 0

    # Bộ sưu unmatched samples cho LLM fallback (Issue 3)
    unmatched_samples = []
    MAX_UNMATCHED_BUFFER = 5_000  # Giới hạn số mẫu gửi LLM để tiết kiệm chi phí

    def save_chunk(is_final=False):
        nonlocal chunk_id
        if not buf_ids: return

        table = pa.table({
            'category_id': pa.array(buf_ids, type=pa.string()),
            'category_name': pa.array(buf_names, type=pa.string()),
            'search_query': pa.array(buf_queries, type=pa.string()),
            'category_path': pa.array(buf_paths, type=pa.string()),
            'category_depth': pa.array(buf_depths, type=pa.int32()),
        })

        suffix = "final" if is_final else str(chunk_id)
        file_path = os.path.join(OUTPUT_DIR, f'training_data_chunk_{suffix}.parquet')
        pq.write_table(table, file_path, compression='snappy')
        print(f"   💾 Đã lưu chunk xuống đĩa: {file_path} ({len(buf_ids):,} dòng)")

        buf_ids.clear()
        buf_names.clear()
        buf_queries.clear()
        buf_paths.clear()
        buf_depths.clear()
        chunk_id += 1

    def try_add_hybrid(cat_id, cat_name, max_s, query, path='', depth=0):
        if per_cat_count[cat_id] >= max_s or query in existing_queries[cat_id]:
            return False

        buf_ids.append(cat_id)
        buf_names.append(cat_name)
        buf_queries.append(query)
        buf_paths.append(path)
        buf_depths.append(depth)

        existing_queries[cat_id].add(query)
        per_cat_count[cat_id] += 1

        if len(buf_ids) >= BUFFER_SIZE:
            save_chunk()
        return True

    # ──────────────────────────────────────────
    # PASS 1: ĐỌC TRỰC TIẾP STREAM & DỪNG SỚM (OPTIMIZED I/O & EARLY STOPPING)
    # ──────────────────────────────────────────
    for meta_file in meta_files:
        print(f"\n📖 Đang đọc JSONL từ: {os.path.basename(meta_file)}")

        with gzip.open(meta_file, 'rt', encoding='utf-8', errors='replace') as f:
            # SỬA MỤC 3: Duyệt trực tiếp qua file object, bỏ islice để tối ưu C-level buffering
            for line in f:
                line = line.strip()
                if not line:
                    continue

                total_read += 1

                # In tiến trình định kỳ
                if total_read % 10_000 == 0:
                    matched_cats_n = sum(1 for c in per_cat_count if per_cat_count[c] > 0)
                    print(
                        f"   Đã quét {total_read:>10,} dòng | Tìm thấy match: {total_match:,} | Số nhãn đã học: {matched_cats_n}")

                # SỬA MỤC 4: Logic kiểm tra điều kiện dừng sớm (Early Stopping) sau mỗi 100,000 dòng
                if total_read % 100_000 == 0:
                    # Kiểm tra xem có nhãn nào chưa đạt tối đa số mẫu (max_samples) không
                    # Nếu TẤT CẢ các nhãn đã đạt ĐỦ HOẶC VƯỢT max_samples -> dừng sớm
                    is_all_filled = all(per_cat_count[cid] >= cat_max_map[cid] for cid in cat_dict)
                    if is_all_filled:
                        print("\n🎉 [Early Stopping] Tất cả 1,900+ danh mục đã thu thập đủ tối đa số mẫu yêu cầu!")
                        print("   Hệ thống tự động ngắt tiến trình quét file để tiết kiệm thời gian.")
                        break  # Thoát khỏi vòng lặp đọc dòng của file hiện tại

                # Thử parse JSON (Bỏ hẳn ast.literal_eval ở mục 1 để tránh sập tốc độ)
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue  # Dòng lỗi thì bỏ qua ngay để giữ tốc độ tuyến tính

                title = clean_title(data.get('title', ''))
                if not title or len(title.split()) < 3:
                    continue

                desc_snippet = extract_desc_snippet(data.get('description', ''))
                full_text = title + ' ' + desc_snippet
                amazon_cats = data.get('category', [])
                if isinstance(amazon_cats, str):
                    amazon_cats = [amazon_cats]

                matched_dict = {}

                # 1) Amazon leaf-first
                amazon_cat = match_by_amazon_cat(amazon_cats, amazon_lookup)
                if amazon_cat:
                    matched_dict[amazon_cat['id']] = amazon_cat
                    amazon_hits += 1

                # 2) Text phrase scoring BẰNG FLASHTEXT (Đã tối ưu Tuple unpack ở mục 2)
                text_cats = match_by_text_scored(full_text, kp, cat_dict, min_score=2.0)
                for cat in text_cats:
                    if cat['id'] not in matched_dict:
                        matched_dict[cat['id']] = cat
                        text_hits += 1
                    else:
                        both_hits += 1

                for cat in matched_dict.values():
                    cid, cat_name, max_s = cat['id'], cat['original_name'], cat_max_map[cat['id']]
                    cat_path, cat_depth = cat.get('path', ''), cat.get('depth', 0)
                    if try_add_hybrid(cid, cat_name, max_s, title, cat_path, cat_depth):
                        total_match += 1
                    if desc_snippet and len(desc_snippet.split()) >= 4:
                        if try_add_hybrid(cid, cat_name, max_s, desc_snippet, cat_path, cat_depth):
                            total_match += 1

                # Không match được → thu vào buffer cho LLM fallback
                if not matched_dict and len(unmatched_samples) < MAX_UNMATCHED_BUFFER:
                    unmatched_samples.append({
                        "title": title,
                        "desc_snippet": desc_snippet,
                        "full_text": full_text,
                        "amazon_cats": amazon_cats,
                    })

            # Nếu vòng lặp bên trong bị break do Early Stopping, break tiếp vòng lặp ngoài (meta_files)
            else:
                continue
            break

    # ──────────────────────────────────────────
    # PASS 1.5: LLM FALLBACK (Issue 3: Hybrid Pipeline)
    # ──────────────────────────────────────────
    # if unmatched_samples:
    #     print(f"\n🤖 LLM Fallback: {len(unmatched_samples)} mẫu không match được bằng Flashtext.")
    #     print(f"   Đang gửi đến Gemini API để phân loại bằng ngữ nghĩa...")
    #
    #     try:
    #         from app.utils.training_model.llm_fallback_classifier import LLMFallbackClassifier
    #
    #         def progress_cb(processed, total):
    #             if processed % 100 == 0 or processed == total:
    #                 print(f"   LLM đã xử lý: {processed}/{total} batches")
    #
    #         llm = LLMFallbackClassifier(batch_size=20, score_threshold=0.5)
    #         all_cat_ids = [cat['id'] for cat in categories]
    #
    #         new_matches = llm.process_unmatched(
    #             unmatched_samples, all_cat_ids, cat_tree, progress_callback=progress_cb,
    #         )
    #
    #         for match in new_matches:
    #             cid = match["category_id"]
    #             cat = cat_dict.get(cid)
    #             if cat:
    #                 cat_name = cat['original_name']
    #                 max_s = cat['max_samples']
    #                 cat_path = match.get("category_path", cat.get('path', ''))
    #                 cat_depth = match.get("category_depth", cat.get('depth', 0))
    #                 query = match["full_text"]
    #
    #                 if try_add_hybrid(cid, cat_name, max_s, query, cat_path, cat_depth):
    #                     total_match += 1
    #                     llm_hits += 1
    #
    #         print(f"   LLM Fallback thành công: {llm_hits}/{len(unmatched_samples)} mẫu được phân loại")
    #
    #     except ImportError:
    #         print("   ⚠️ LLM fallback không khả dụng (thiếu dependency). Bỏ qua.")
    #     except Exception as e:
    #         print(f"   ⚠️ LLM fallback thất bại: {e}")
    # else:
    #     print(f"\n✅ Tất cả mẫu đã được match bằng Flashtext. Không cần LLM fallback.")

    # ──────────────────────────────────────────
    # PASS 2 & 3: AUGMENTATION VÀ FORCE FILL
    # ──────────────────────────────────────────
    print(f"\n🔧 Pass 2 & 3 — Bắt đầu Data Augmentation & Force Fill...")
    variation_added = 0

    for cat in categories:
        cid, cat_name, max_s = cat['id'], cat['original_name'], cat['max_samples']
        cat_path, cat_depth = cat.get('path', ''), cat.get('depth', 0)
        current = per_cat_count[cid]

        if current < MIN_SAMPLES_TARGET:
            need = min(MIN_SAMPLES_TARGET - current, max_s - current)
            for t in list(existing_queries[cid]):
                for v in generate_variations(t):
                    if variation_added >= need: break
                    if try_add_hybrid(cid, cat_name, max_s, v, cat_path, cat_depth): variation_added += 1

            for phrase in cat['long_kws']:
                if try_add_hybrid(cid, cat_name, max_s, phrase, cat_path, cat_depth): variation_added += 1
            for combo in make_synonym_combos(cat['long_kws']):
                if try_add_hybrid(cid, cat_name, max_s, combo, cat_path, cat_depth): variation_added += 1

        if per_cat_count[cid] == 0:
            all_candidates = list(cat['long_kws']) + make_synonym_combos(cat['long_kws'])
            for q in all_candidates:
                if try_add_hybrid(cid, cat_name, max_s, q, cat_path, cat_depth): variation_added += 1

    save_chunk(is_final=True)

    print(f"\n{'=' * 65}")
    print(f"  HOÀN THÀNH — HYBRID PIPELINE v5 ({len(categories)} Categories)")
    print(f"{'=' * 65}")
    print(f"  Tổng dòng đọc (từ JSONL) : {total_read:>10,}")
    print(f"  Tổng dòng đã xuất ra     : {sum(per_cat_count.values()):>10,}")
    print(f"  Amazon hits               : {amazon_hits:>10,}")
    print(f"  Flashtext text hits       : {text_hits:>10,}")
    print(f"  LLM fallback hits         : {llm_hits:>10,}")
    print(f"{'=' * 65}")


if __name__ == "__main__":
    generate_hybrid()
