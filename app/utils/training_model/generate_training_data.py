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

# Cố định seed
random.seed(42)

# ─────────────────────────────────────────────
# 1. CẤU HÌNH (CONFIGURATIONS)
# ─────────────────────────────────────────────
DATA_DIR = r'D:\Thực tập MB\Shopping_Research_Agent_V1_3\data'

METADATA_GLOB = os.path.join(DATA_DIR, 'meta_Clothing_Shoes_and_Jewelry.jsonl.gz')
CATEGORY_FILE = os.path.join(DATA_DIR, 'category.csv')
OUTPUT_DIR    = os.path.join(DATA_DIR, 'parquet_chunks')
os.makedirs(OUTPUT_DIR, exist_ok=True)

MIN_SAMPLES_TARGET = 300
BUFFER_SIZE = 500_000


# ─────────────────────────────────────────────
# 2. DICTIONARIES & RULE SETS
# ─────────────────────────────────────────────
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

SYNONYMS = {
    "Furisode Kimonos":                  ["furisode", "coming of age kimono", "seijin no hi kimono"],
    "Tomesode & Houmongi Kimonos":       ["tomesode", "houmongi", "homongi", "formal kimono women"],
    "Iromuji Kimonos":                   ["iromuji", "single color kimono", "plain kimono"],
    "Komon Kimonos":                     ["komon", "casual kimono"],
    "Bridal Kimonos":                    ["shiromuku", "uchikake", "wedding kimono"],
    "Kimono Coats":                      ["kimono coat", "michiyuki coat", "kimono style coat"],
    "Kimono Outerwear":                  ["kimono cardigan", "kimono robe", "kimono wrap", "kimono duster"],
    "Haori Jackets":                     ["haori", "haori jacket", "japanese haori"],
    "Yukata":                            ["yukata", "festival kimono", "summer kimono", "yukata robe"],
    "Hakama Trousers":                   ["hakama", "kendo pants", "aikido pants", "hakama pants"],
    "Casual Kimonos":                    ["casual kimono", "everyday kimono", "cotton kimono"],
    "Kimonos":                           ["kimono", "japanese kimono", "traditional kimono"],
    "Baptism & Communion Dresses":       ["baptism dress", "christening dress", "communion dress", "baptismal gown"],
    "Dirndls":                           ["dirndl", "oktoberfest dress", "bavarian dress", "dirndl dress"],
    "Saris & Lehengas":                  ["sari", "saree", "lehenga", "salwar kameez", "anarkali"],
    "Ghillie Suits":                     ["ghillie suit", "sniper suit", "camouflage ghillie", "ghillie camo"],
    "Chaps":                             ["chaps", "leather chaps", "cowboy chaps", "rodeo chaps"],
    "Bicycle Skinsuits":                 ["cycling skinsuit", "aero cycling suit", "bicycle skinsuit", "trisuit cycling"],
    "Bicycle Bibs":                      ["bib shorts cycling", "cycling bib shorts", "bicycle bib", "bib tights cycling"],
    "Bicycle Tights":                    ["cycling tights", "bike tights", "bicycle tights", "cycling leggings"],
    "Bicycle Jerseys":                   ["cycling jersey", "bike jersey", "bicycle jersey", "cycling top jersey"],
    "Bicycle Activewear":                ["cycling activewear", "bicycle activewear", "cycling kit clothing", "cycling wear"],
    "Bicycle Shorts & Briefs":           ["cycling shorts", "bike shorts", "bicycle shorts", "spinning shorts"],
    "Snow Pants & Suits":                ["snow pants", "ski pants", "snowsuit", "ski suit", "snow bibs"],
    "Hunting & Tactical Pants":          ["tactical pants", "hunting pants", "camo pants tactical", "tactical trousers"],
    "Hunting & Fishing Vests":           ["hunting vest", "fishing vest", "tackle vest", "hunting fishing vest"],
    "Hunting Clothing":                  ["hunting camo", "blaze orange hunting", "hunting gear clothing"],
    "Motorcycle Suits":                  ["motorcycle suit", "racing leathers", "moto racing suit"],
    "Motorcycle Jackets":                ["motorcycle jacket", "biker jacket", "moto jacket", "motorbike jacket"],
    "Motorcycle Pants":                  ["motorcycle pants", "moto pants", "motorbike pants", "riding pants motorcycle"],
    "Motorcycle Protective Clothing":    ["motorcycle gear", "moto protective gear", "motorcycle protective wear"],
    "Martial Arts Uniforms":             ["gi", "dobok", "judogi", "karategi", "bjj gi", "martial arts gi"],
    "Martial Arts Shorts":               ["mma shorts", "bjj shorts", "grappling shorts", "fight shorts mma"],
    "Boxing Shorts":                     ["boxing shorts", "boxing trunks", "fighter boxing shorts"],
    "Wrestling Uniforms":                ["wrestling singlet", "singlet wrestling", "wrestling uniform"],
    "Flight Suits":                      ["flight suit", "pilot suit", "aviator suit", "flight jumpsuit"],
    "Officiating Uniforms":              ["referee shirt", "umpire uniform", "referee uniform", "official referee"],
    "Garter Belts":                      ["garter belt", "suspender belt", "lingerie garter belt"],
    "Garters":                           ["garter", "leg garter", "bridal garter", "thigh garter"],
    "Long Johns":                        ["long johns", "thermal underwear", "thermal base layer"],
    "Hosiery":                           ["hosiery", "nylons", "pantyhose", "stockings hosiery", "sheer tights"],
    "Food Service Uniforms":             ["chef uniform", "kitchen uniform", "food service uniform", "restaurant uniform"],
    "Security Uniforms":                 ["security guard uniform", "security shirt uniform", "guard security uniform"],
    "Contractor Pants & Coveralls":      ["work coveralls", "mechanic coveralls", "coveralls work", "bib work overalls"],
    "Rain Suits":                        ["rain suit", "waterproof rain suit", "rain jacket pants set"],
    "Rain Pants":                        ["rain pants", "waterproof pants", "waterproof rain pants"],
    "Paintball Clothing":                ["paintball pants", "paintball jersey", "paintball clothing gear"],
    "Petticoats & Pettipants":           ["petticoat", "pettipant", "crinoline", "slip petticoat"],
    "Leotards & Unitards":               ["leotard", "unitard", "gymnastics leotard", "dance leotard"],
    "Skorts":                            ["skort", "skirt shorts", "skort skirt"],
    "Tuxedos":                           ["tuxedo", "tux formal", "black tie tuxedo"],
    "Pant Suits":                        ["pant suit women", "womens pantsuit", "power suit women"],
    "Skirt Suits":                       ["skirt suit women", "business skirt suit", "pencil skirt suit"],
    "Jumpsuits & Rompers":               ["jumpsuit women", "romper women", "playsuit jumpsuit"],
    "Nightgowns":                        ["nightgown", "nightdress", "sleep gown nightgown"],
    "Sleepwear & Loungewear":            ["sleepwear set", "pajama sleepwear", "lounge wear set"],
    "Shapewear":                         ["shapewear", "body shaper", "waist cincher shapewear"],
    "Breast Petals & Concealers":        ["nipple covers", "breast petals", "pasties nipple", "nipple concealer"],
    "Breast Enhancing Inserts":          ["breast insert", "silicone bra insert", "push up bra insert"],
    "Bra Accessories":                   ["bra extender", "bra accessory", "bra converter"],
    "Bra Straps & Extenders":            ["bra strap", "clear bra strap", "bra extender strap"],
    "Bra Strap Pads":                    ["bra pad", "bra strap cushion", "shoulder pad bra strap"],
    "Underwear Slips":                   ["slip underwear", "half slip", "full length slip", "underskirt slip"],
    "Jock Straps":                       ["jockstrap", "jock strap athletic", "athletic jockstrap"],
    "Chef's Jackets":                    ["chef jacket", "chef coat", "cook jacket"],
    "Chef's Pants":                      ["chef pants", "cook pants", "kitchen chef pants"],
    "Chef's Hats":                       ["chef hat", "toque hat", "chef toque", "cook hat"],
    "White Coats":                       ["white lab coat", "lab coat", "doctor white coat", "medical coat"],
    "Softball Uniforms":                 ["softball uniform", "softball jersey", "softball pants uniform"],
    "Cricket Uniforms":                  ["cricket whites", "cricket uniform", "cricket jersey whites"],
    "Cheerleading Uniforms":             ["cheer uniform", "cheerleader outfit", "cheerleading outfit"],
    "Hockey Uniforms":                   ["hockey jersey", "ice hockey jersey", "hockey uniform"],
    "American Football Pants":           ["football pants", "football girdle pants"],
    "American Football Uniforms":        ["football uniform", "american football jersey", "football game uniform"],
    "Basketball Uniforms":               ["basketball jersey", "basketball game uniform", "bball jersey"],
    "Soccer Uniforms":                   ["soccer jersey", "football soccer kit", "soccer uniform kit"],
    "Baseball Uniforms":                 ["baseball uniform", "baseball jersey", "baseball pants uniform"],
    "Sports Uniforms":                   ["sports team uniform", "athletic team uniform", "game uniform sports"],
    "Uniforms":                          ["work uniform", "professional uniform", "staff uniform"],
    "Lingerie Accessories":              ["lingerie accessory", "garter clip", "stocking suspender"],
    "Traditional Leather Pants":         ["leather pants", "lederhosen", "leather trousers traditional"],
    "Japanese Black Formal Wear":        ["montsuki", "haori hakama set", "black formal kimono"],
    "Traditional & Ceremonial Clothing": ["hanbok", "ao dai", "cheongsam", "qipao", "dashiki", "kaftan"],
    "Religious Ceremonial Clothing":     ["clergy robe", "vestment robe", "church robe", "surplice vestment"],
    "Military Uniforms":                 ["military uniform", "army uniform", "tactical military"],
    "Dance Dresses, Skirts & Costumes":  ["dance dress", "dance costume", "ballroom dress", "latin dance costume"],
    "Overalls":                          ["overalls bib", "bib overalls", "dungarees overalls"],
    "School Uniforms":                   ["school uniform", "student uniform", "school dress uniform"],
    "Baby One-Pieces":                   ["baby onesie", "infant bodysuit", "baby snap bodysuit"],
    "Baby & Toddler Diaper Covers":      ["diaper cover", "diaper bloomer", "baby diaper cover"],
    "Baby & Toddler Socks & Tights":     ["baby socks", "infant socks", "toddler socks tights"],
    "Baby & Toddler Tops":               ["baby shirt", "infant top shirt", "toddler top"],
    "Baby & Toddler Bottoms":            ["baby pants", "infant pants bottom", "toddler pants bottom"],
    "Baby & Toddler Dresses":            ["baby dress", "infant dress", "toddler dress girl"],
    "Baby & Toddler Outerwear":          ["baby jacket", "infant jacket coat", "toddler jacket"],
    "Baby & Toddler Outfits":            ["baby outfit set", "infant outfit set", "toddler outfit"],
    "Baby & Toddler Sleepwear":          ["baby pajamas", "infant sleeper", "baby sleep sack"],
    "Baby & Toddler Swimwear":           ["baby swimsuit", "infant swimwear", "toddler swim"],
    "Baby & Toddler Clothing":           ["baby clothes", "infant clothing", "newborn clothes"],
    "Lingerie":                          ["lingerie set", "sexy lingerie", "lace lingerie"],
    "Robes":                             ["bathrobe", "bath robe", "dressing gown robe"],
    "Pajamas":                           ["pajamas", "pyjamas", "pajama set"],
    "Coats & Jackets":                   ["winter coat", "down jacket", "parka jacket"],
    "Toddler Underwear":                 ["toddler underwear", "training pants toddler", "potty training pants"],
    "Long Skirts":                       ["maxi skirt", "long maxi skirt", "floor length skirt"],
    "Mini Skirts":                       ["mini skirt", "micro mini skirt", "short mini skirt"],
    "Knee-Length Skirts":                ["knee length skirt", "midi skirt", "pencil midi skirt"],
    "Wedding Dresses":                   ["wedding dress", "bridal gown", "wedding gown"],
    "Wedding & Bridal Party Dresses":    ["bridesmaid dress", "maid of honor dress", "bridal party dress"],
    "Bridal Party Dresses":              ["bridesmaid gown", "flower girl dress", "bridal maid dress"],
    "Shirts & Tops":                     ["womens shirts tops", "mens shirts tops", "casual shirt top", "fashion top shirt"],
    "Outfit Sets":                       ["matching outfit set", "two piece set outfit", "coordinates outfit"],
    "Underwear & Socks":                 ["underwear socks bundle", "underwear sock set", "socks underwear pack"],
    "Apparel & Accessories":             ["clothing accessories", "apparel accessories set", "fashion accessories"],
    "Nightgowns":                        ["nightgown sleepwear", "chemise nightgown", "sleep nightgown"],
    "One-Pieces":                        ["one piece bodysuit", "one piece swimsuit", "unitard one piece"],
    "Dresses":                           ["womens dress", "casual dress", "summer dress women"],
    "Pants":                             ["womens pants", "mens trousers", "casual trousers"],
    "Shorts":                            ["womens shorts", "casual shorts", "athletic shorts"],
    "Skirts":                            ["womens skirt", "casual fashion skirt", "flared skirt"],
    "Socks":                             ["ankle socks", "crew socks", "athletic socks pair"],
    "Bras":                              ["sports bra", "bralette", "bra underwire women"],
    "Underwear":                         ["womens underwear briefs", "mens underwear boxer", "underwear briefs"],
    "Swimwear":                          ["womens swimwear", "bikini swimwear", "one piece swimwear"],
    "Outerwear":                         ["womens outerwear", "winter outerwear jacket", "outdoor winter jacket"],
    "Suits":                             ["mens suit", "business formal suit", "suit blazer pants"],
    "Vests":                             ["mens vest", "puffer vest", "casual vest"],
    "Activewear":                        ["womens activewear", "workout activewear", "gym activewear"],
    "Loungewear":                        ["womens loungewear", "cozy loungewear", "lounge wear home"],
}

# ─────────────────────────────────────────────
# 3. TEXT CLEANING & PROCESSING NLP
# ─────────────────────────────────────────────
_RE_HTML     = re.compile(r'<[^>]+>')
_RE_NOISE    = re.compile(r'\b(pack|set|lot|bundle|qty|quantity|piece|count)\s+of\s+\d+\b', re.I)
_RE_BRACKET  = re.compile(r'[\[\(][^\]\)]{0,40}[\]\)]')
_RE_SPECIAL  = re.compile(r'[^\w\s\-\'\,\.]')
_RE_SPACES   = re.compile(r'\s{2,}')
_RE_PIPE     = re.compile(r'\s*[\|\/\\]\s*.*$')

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

    def add(w): variants.add(' '.join(prefix + [w]).strip())

    if last.endswith('ies') and len(last) > 3: add(last[:-3] + 'y')
    elif last.endswith('ses') or last.endswith('xes') or last.endswith('zes'): add(last[:-2])
    elif last.endswith('ches') or last.endswith('shes'): add(last[:-2])
    elif last.endswith('s') and not last.endswith('ss') and len(last) > 2: add(last[:-1])

    if last.endswith('y') and len(last) > 2 and last[-2] not in 'aeiou': add(last[:-1] + 'ies')
    elif last.endswith(('s', 'x', 'z')): add(last + 'es')
    elif last.endswith('ch') or last.endswith('sh'): add(last + 'es')
    elif not last.endswith('s'): add(last + 's')

    return list(variants)

# ─────────────────────────────────────────────
# 4. DATA INDEXING (SUPER OPTIMIZED WITH FLASHTEXT)
# ─────────────────────────────────────────────
def load_categories(file_path):
    """Đọc file CSV và trả về danh sách category cùng các từ khóa"""
    categories = []
    with open(file_path, mode='r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            original_name = row['name'].strip()
            if not original_name: continue

            # KHÔNG LỌC DEPTH NỮA (Theo đúng yêu cầu của bạn)

            clean_name  = original_name.lower()
            extra_syns  = SYNONYMS.get(original_name, [])

            all_phrases = set()
            for v in phrase_variants(clean_name): all_phrases.add(v)

            words = re.findall(r'\w+', clean_name)
            meaningful_words = [w for w in words if w not in STOP_WORDS and len(w) > 2]
            if len(meaningful_words) >= 2:
                joined = ' '.join(meaningful_words)
                if joined != clean_name:
                    for v in phrase_variants(joined): all_phrases.add(v)

            for syn in extra_syns:
                syn_l = syn.lower().strip()
                if len(syn_l.split()) >= 2:
                    for v in phrase_variants(syn_l): all_phrases.add(v)

            all_single_words = set(words)
            for syn in extra_syns:
                if len(syn.split()) == 1: all_single_words.add(syn.lower())

            short_kws = list(set([
                w for w in all_single_words
                if w not in STOP_WORDS and w not in GENERIC_CLOTHING_WORDS and len(w) > 2
            ]))

            categories.append({
                'id':            row['id'],
                'original_name': original_name,
                'long_kws':      list(all_phrases),
                'short_kws':     short_kws,
                'amazon_keys':   [clean_name] + [s.lower().strip() for s in extra_syns],
                'is_generic':    original_name in GENERIC_CATEGORIES,
                'max_samples':   get_max_samples(original_name),
            })
    return categories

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
        clean_name = f"{score}|{','.join(cids_unique)}"
        kp.add_keyword(kw, clean_name)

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
    scores  = defaultdict(float)

    # O(N) extraction! Cực kỳ nhanh.
    found_matches = kp.extract_keywords(full_text)
    if not found_matches:
        return []

    for hit in found_matches:
        score_str, cids_str = hit.split('|')
        score = float(score_str)
        for cid in cids_str.split(','):
            scores[cid] += score

    qualified = [(cid, s) for cid, s in scores.items() if s >= min_score]
    if not qualified: return []

    qualified.sort(key=lambda x: -x[1])
    return [cat_dict[cid] for cid, _ in qualified[:4]]

# ─────────────────────────────────────────────
# 6. DATA AUGMENTATION
# ─────────────────────────────────────────────
def generate_variations(title: str) -> list:
    words = title.split()
    variants = [title]
    if len(words) > 4: variants.append(' '.join(words[2:]))
    if len(words) > 4: variants.append(' '.join(words[:-2]))
    if len(words) > 6:
        mid = len(words) // 2
        variants.append(' '.join(words[mid-2:mid+2]))

    seen, result = set(), []
    for v in variants:
        v = v.strip()
        if v and len(v.split()) >= 3 and v not in seen:
            seen.add(v)
            result.append(v)
    return result

def make_synonym_combos(phrases: list) -> list:
    combos = []
    multi  = [p for p in phrases if len(p.split()) >= 2]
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
    categories = load_categories(CATEGORY_FILE)

    # Tạo dictionary để truy xuất nhanh category bằng ID
    cat_dict = {cat['id']: cat for cat in categories}
    cat_max_map  = {cat['id']: cat['max_samples'] for cat in categories}

    print(f"⚡ Đang nén các từ khóa vào Cây Trie Aho-Corasick...")
    amazon_lookup, kp = build_lookup_indexes(categories)

    existing_queries = defaultdict(set)
    per_cat_count = defaultdict(int)

    buf_ids, buf_names, buf_queries = [], [], []
    chunk_id = 0

    total_read = total_match = amazon_hits = text_hits = both_hits = 0

    def save_chunk(is_final=False):
        nonlocal chunk_id
        if not buf_ids: return

        table = pa.table({
            'category_id':   pa.array(buf_ids, type=pa.string()),
            'category_name': pa.array(buf_names, type=pa.string()),
            'search_query':  pa.array(buf_queries, type=pa.string()),
        })

        suffix = "final" if is_final else str(chunk_id)
        file_path = os.path.join(OUTPUT_DIR, f'training_data_chunk_{suffix}.parquet')
        pq.write_table(table, file_path, compression='snappy')
        print(f"   💾 Đã lưu chunk xuống đĩa: {file_path} ({len(buf_ids):,} dòng)")

        buf_ids.clear(); buf_names.clear(); buf_queries.clear()
        chunk_id += 1

    def try_add_hybrid(cat_id, cat_name, max_s, query):
        if per_cat_count[cat_id] >= max_s or query in existing_queries[cat_id]:
            return False

        buf_ids.append(cat_id)
        buf_names.append(cat_name)
        buf_queries.append(query)

        existing_queries[cat_id].add(query)
        per_cat_count[cat_id] += 1

        if len(buf_ids) >= BUFFER_SIZE:
            save_chunk()
        return True

    # ──────────────────────────────────────────
    # PASS 1: ĐỌC THEO LÔ (BATCH PROCESSING)
    # ──────────────────────────────────────────
    for meta_file in meta_files:
        print(f"\n📖 Đang đọc JSONL từ: {os.path.basename(meta_file)}")
        with gzip.open(meta_file, 'rt', encoding='utf-8', errors='replace') as f:
            while True:
                # Tối ưu I/O: Đọc 20,000 dòng 1 lúc vào RAM rồi mới xử lý
                lines = list(islice(f, 20_000))
                if not lines:
                    break

                for line in lines:
                    line = line.strip()
                    if not line: continue

                    total_read += 1
                    if total_read % 10_000 == 0:
                        matched_cats_n = sum(1 for c in per_cat_count if per_cat_count[c] > 0)
                        print(f"   Đã quét {total_read:>10,} dòng | Tìm thấy match: {total_match:,} | Số nhãn đã học: {matched_cats_n}")

                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        try:
                            data = ast.literal_eval(line)
                        except Exception:
                            continue

                    title = clean_title(data.get('title', ''))
                    if not title or len(title.split()) < 3: continue

                    desc_snippet = extract_desc_snippet(data.get('description', ''))
                    full_text    = title + ' ' + desc_snippet
                    amazon_cats  = data.get('category', [])
                    if isinstance(amazon_cats, str): amazon_cats = [amazon_cats]

                    matched_dict = {}

                    # 1) Amazon leaf-first
                    amazon_cat = match_by_amazon_cat(amazon_cats, amazon_lookup)
                    if amazon_cat:
                        matched_dict[amazon_cat['id']] = amazon_cat
                        amazon_hits += 1

                    # 2) Text phrase scoring BẰNG FLASHTEXT
                    text_cats = match_by_text_scored(full_text, kp, cat_dict, min_score=2.0)
                    for cat in text_cats:
                        if cat['id'] not in matched_dict:
                            matched_dict[cat['id']] = cat
                            text_hits += 1
                        else:
                            both_hits += 1

                    for cat in matched_dict.values():
                        cid, cat_name, max_s = cat['id'], cat['original_name'], cat_max_map[cat['id']]
                        if try_add_hybrid(cid, cat_name, max_s, title):
                            total_match += 1
                        if desc_snippet and len(desc_snippet.split()) >= 4:
                            if try_add_hybrid(cid, cat_name, max_s, desc_snippet):
                                total_match += 1

    # ──────────────────────────────────────────
    # PASS 2 & 3: AUGMENTATION VÀ FORCE FILL
    # ──────────────────────────────────────────
    print(f"\n🔧 Pass 2 & 3 — Bắt đầu Data Augmentation & Force Fill...")
    variation_added = 0

    for cat in categories:
        cid, cat_name, max_s = cat['id'], cat['original_name'], cat['max_samples']
        current = per_cat_count[cid]

        if current < MIN_SAMPLES_TARGET:
            need = min(MIN_SAMPLES_TARGET - current, max_s - current)
            for t in list(existing_queries[cid]):
                for v in generate_variations(t):
                    if variation_added >= need: break
                    if try_add_hybrid(cid, cat_name, max_s, v): variation_added += 1

            for phrase in cat['long_kws']:
                if try_add_hybrid(cid, cat_name, max_s, phrase): variation_added += 1
            for combo in make_synonym_combos(cat['long_kws']):
                if try_add_hybrid(cid, cat_name, max_s, combo): variation_added += 1

        if per_cat_count[cid] == 0:
            all_candidates = list(cat['long_kws']) + make_synonym_combos(cat['long_kws'])
            for q in all_candidates:
                if try_add_hybrid(cid, cat_name, max_s, q): variation_added += 1

    save_chunk(is_final=True)

    print(f"\n{'='*65}")
    print(f"  HOÀN THÀNH — ULTIMATE PIPELINE (1900+ Categories)")
    print(f"{'='*65}")
    print(f"  Tổng dòng đọc (từ JSONL) : {total_read:>10,}")
    print(f"  Tổng dòng đã xuất ra     : {sum(per_cat_count.values()):>10,}")
    print(f"{'='*65}")

if __name__ == "__main__":
    generate_hybrid()