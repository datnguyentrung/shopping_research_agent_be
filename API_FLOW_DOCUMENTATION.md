# API Flow Documentation: @router.post("/recommend")

## 📍 Endpoint Overview
```python
@router.post(
    "/recommend",
    response_model=list[PersonalizedRecommendationResponse],
    summary="Gợi ý trang phục cá nhân hóa",
)
async def recommend_outfit(
    person_image_url: Optional[str],      # ✓ REQUIRED
    product_image_url: Optional[str],     # ✗ Optional
    product_name: Optional[str],          # ✗ Optional
    db: Session,                          # Auto Dep
    current_user: Optional[UUID],         # Auto Dep
)
```

---

## 🔄 Function Call Flow (với Logging)

### **STEP 0: API Entry Point**
```
[LOG] ⟿ Endpoint gọi | user_id=<UUID> | product_image_url=✓/✗ | product_name=... | guest=yes/no
```
- Đăng ký tất cả input parameters
- Xác định user type (authenticated vs guest)

---

### **STEP 1: Input Validation**
```python
# Check: person_image_url KHÔNG ĐƯỢC None
if not person_image_url:
    [ERROR LOG] ✗ Validation failed: person_image_url is required
    → HTTPException(status_code=400)
else:
    [INFO LOG] ✓ Validation passed | person_image_url len=<length>

# Check: Nếu guest accounts không có product info
if not product_image_url and not product_name and current_user is None:
    [WARNING LOG] ⚠ Guest account, no product info → will search general styles
```

---

### **STEP 2: Download Person Image (nếu URL)**

**Case A: URL person image**
```
if person_image_url.startswith("http://") or startswith("https://"):
    [INFO LOG] → Downloading person image from URL...
    
    ↓ Call: await download_image_from_url(person_image_url)
      (tạo temp file trong system)
    
    [INFO LOG] ✓ Downloaded person image to: <temp_path>
    flag: is_person_image_temp = True
```

**Case B: Local person image**
```
else:
    [INFO LOG] ✓ Using local person image: <path>
    flag: is_person_image_temp = False
```

---

### **STEP 3: Call Main Service Function**

```python
[INFO LOG] → Gọi get_personalized_outfit_recommendations() | 
            user_id=<UUID> | product_image_url=✓/✗ | product_name=... | trace_id=...

[INFO LOG] [Hàm bên trong sẽ log]:
├─ STEP A: [Parallel] Fetch user styles + Analyze person image
├─ STEP B: [If product] Detect category via Vision Agent or heuristics  
└─ STEP C: [Parallel] For each category → Search + Rerank
   (run_parallel_searches + rank_products_with_llm_stream)

start_time = time.time()
```

#### **Hàm được gọi:**
```
get_personalized_outfit_recommendations(
    db=db,
    user_id=current_user (UUID hoặc None)
    user_image_path=person_image_path,
    product_image_url=product_image_url hoặc None,
    product_name=product_name hoặc None,
    trace_id=str(current_user) hoặc "guest"
)
```

---

### **STEP 3A: Inside get_personalized_outfit_recommendations() - Sub Steps**

#### **3A.1: STEP A - Fetch User Styles + Analyze Person Image [Parallel]**
```python
# Task 1: Fetch user's top 3 styles từ DB
repo.get_top_3_style_by_user_id(user_id)
  → Returns: List[UserStyle]
  Example: [UserStyle(style_id="minimalist"), UserStyle(style_id="vintage"), ...]

# Task 2: Analyze person image (detect body type, skin tone, current style)
analyze_person_image(user_image_path)
  → Returns: Dict
  Example: {
      "body_type": "slim",
      "skin_tone": "warm",
      "current_style": "minimalist"
    }

# Chạy song song (asyncio.gather)
top_styles, person_attrs = await asyncio.gather(
    top_styles_task, person_attrs_task, return_exceptions=True
)

[SERVICE LOG]
├─ [PersonalizedRec] user=<UUID> styles=["minimalist", "vintage"] person={"body_type": "slim", ...}
```

---

#### **3A.2: STEP B - Detect Product Category [Nếu có product]**
```python
# Case B1: Nếu có product_image_url
if product_image_url:
    product_temp_path = await download_image_from_url(product_image_url) [if HTTP]
    
    # Gọi Vision Agent để phân tích
    garment_description, detected_category = await generate_dynamic_garment_des(
        garment_image_path=product_temp_path,
        product_name=product_name or "clothing item"
    )
    
    [SERVICE LOG] [PersonalizedRec] Vision category: "Upper-body" (hoặc "Lower-body", "Dress")

# Case B2: Nếu không có image nhưng có product_name
elif product_name:
    detected_category = _infer_category_from_name(product_name)  # Heuristic
    [SERVICE LOG] [PersonalizedRec] Heuristic category: "Upper-body"

# Case B3: Không có product info
else:
    detected_category = None
    [SERVICE LOG] [PersonalizedRec] No product → searching Upper + Lower in parallel
```

**Complement Map:**
```
Upper-body → Search: Lower-body
Lower-body → Search: Upper-body
Dress      → Search: Upper-body + Lower-body (cả 2)
None       → Search: Upper-body + Lower-body (cả 2)
```

---

#### **3A.3: STEP C - Search + Rerank cho Mỗi Category [Parallel]**

**For each complementary category (Upper-body / Lower-body):**

```python
# 1. Build search query
query = _build_search_query(
    category="Upper-body",
    top_styles=[UserStyle(style_id="minimalist"), ...],
    product_context="quần jean xanh",  # Nếu có product
    person_context="slim minimalist"    # From person analysis
)
# Result: "áo thun basic tối giản phù hợp slim minimalist phối với quần jean xanh"

# 2. Build user message for reranker
user_message = _build_user_message(...)
# Result: "Gợi ý áo phong cách minimalist, vintage phù hợp vóc dáng slim, ..."

# 3. Search: run_parallel_searches(keyword_vi=query)
#    ├─ Vertex Search API (Google)
#    └─ Serper Search API (Web)
raw_products = await run_parallel_searches(keyword_vi=query, trace_id=...)
[SERVICE LOG] [PersonalizedRec] raw=<N> products from parallel search

# 4. Rerank + Stream: rank_products_with_llm_stream(...)
#    ├─ LLM evaluates each product
#    ├─ Scores them against user style + person attributes
#    └─ Returns top N (5-10)
ranked_products = []
async for product in rank_products_with_llm_stream(
    filtered_products=raw_products,
    user_message=user_message,
    answers=[...style_answers...],
    trace_id=trace_id,
):
    ranked_products.append(product)
    if len(ranked_products) >= 10:  # MAX_PRODUCTS
        break

# 5. Fallback: Nếu rerank products < 5, bổ sung từ raw
if len(ranked_products) < 5:  # MIN_PRODUCTS
    ranked_products += [p for p in raw_products if p not in ranked_products][:remaining]

[SERVICE LOG] [PersonalizedRec] Final ranked count: <N>
```

**Response từ Search API:**
```
CapturedData {
    platform: str,              # "shopee", "lazada", etc.
    product_id: str/int,
    product_url: str,
    name: str,
    price_current: float,
    price_original: float (optional),
    currency: str,              # "VND"
    main_image: str,
    rating_star: float,         # 0-5
    rating_count: int,
    sold_count: int (optional),
    shop: ShopInfo {
        shop_id: str,
        shop_name: str,
        shop_location: str (optional)
    },
    tier_variations: List[TierVariation]  # Size, color options
}
```

---

### **STEP 4: Response Handling**

```python
# Timeout/Completion
elapsed = time.time() - start_time
[INFO LOG] ✓ get_personalized_outfit_recommendations() completed in <0.50>s | 
           returned <2> category group(s)
```

**Response Structure:**
```python
List[PersonalizedRecommendationResponse] = [
    {
        product_category: "Upper-body",
        products: [CapturedData, CapturedData, ...]  # 5-10 items
    },
    {
        product_category: "Lower-body",
        products: [CapturedData, CapturedData, ...]  # 5-10 items
    }
]
```

---

### **STEP 5: Cleanup & Final Response**

**Cleanup temp image:**
```python
finally:
    if is_person_image_temp and os.path.exists(person_image_path):
        os.remove(person_image_path)
        [INFO LOG] ✓ Cleaned up temp person image: <path>
```

**Validate results:**
```python
if not results:
    [ERROR LOG] ✗ No results returned
    → HTTPException(status_code=404)
```

**Log response structure:**
```
[INFO LOG] → Response structure:
[INFO LOG] 1. Category=Upper-body | products=8
[DEBUG LOG]   ├─ Product 1: id=123 | name="Áo thun cotton..." | price=150000 | rating=4.8 | shop="FashionShop"
[DEBUG LOG]   ├─ Product 2: id=124 | name="Áo sơ mi..." | price=250000 | rating=4.5 | shop="...
[DEBUG LOG]   ├─ Product 3: id=125 | name="..." | price=... | rating=... | shop=...
[DEBUG LOG]   └─ ... và 5 sản phẩm khác
[INFO LOG] 2. Category=Lower-body | products=7
[DEBUG LOG]   ├─ Product 1: ...
[INFO LOG] ✓ Final response: 2 category(ies) with 15 total product(s)

return results  # → HTTP 200 with PersonalizedRecommendationResponse[]
```

---

## 📊 Complete Call Chain

```
┌─ @router.post("/recommend") async recommend_outfit()
│  ├─ STEP 0: Log API entry with all parameters
│  ├─ STEP 1: Validate person_image_url (REQUIRED)
│  ├─ STEP 2: Download person image if HTTP URL
│  │
│  ├─ STEP 3: Call get_personalized_outfit_recommendations()
│  │  ├─ 3A.1: [Parallel] Fetch user styles + Analyze person image
│  │  │  ├─ repo.get_top_3_style_by_user_id(user_id) → List[UserStyle]
│  │  │  └─ analyze_person_image(user_image_path) → Dict{body_type, skin_tone, ...}
│  │  │
│  │  ├─ 3A.2: Detect product category [if product]
│  │  │  ├─ If product_image_url: generate_dynamic_garment_des() → category
│  │  │  └─ Else if product_name: _infer_category_from_name() → category
│  │  │
│  │  └─ 3A.3: [Parallel] For each complementary category
│  │     ├─ _build_search_query(category, styles, product_context, person_context)
│  │     ├─ run_parallel_searches(keyword_vi) → [Vertex + Serper] → raw_products
│  │     ├─ rank_products_with_llm_stream(raw_products, user_message, ...) → ranked_products
│  │     └─ Fallback: bổ sung products nếu < MIN_PRODUCTS
│  │
│  ├─ STEP 4: Log response structure + timing
│  ├─ STEP 5: Cleanup temp files + final validation
│  └─ return List[PersonalizedRecommendationResponse]
│     └─ HTTP 200 with results or HTTP 400/404 on error
```

---

## 📝 Log Levels & Examples

### **INFO Level (Normal flow)**
```
[API:recommend_outfit] ⟿ Endpoint gọi | user_id=550e8400-e29b-41d4-a716-446655440000 | product_image_url=✓ có URL | product_name='Quần jean xanh' | guest=no
[API:recommend_outfit] ✓ Validation passed | person_image_url len=98
[API:recommend_outfit] → Downloading person image from URL...
[API:recommend_outfit] ✓ Downloaded person image to: C:\Temp\img_12345.jpg
[API:recommend_outfit] → Gọi get_personalized_outfit_recommendations() | ...
[get_personalized_outfit_recommendations →] STEP A: [Parallel] Fetch user styles + Analyze person image
[get_personalized_outfit_recommendations →] STEP B: [If product] Detect category via Vision Agent or heuristics
[get_personalized_outfit_recommendations →] STEP C: [Parallel] For each category → Search + Rerank (run_parallel_searches + rank_products_with_llm_stream)
[API:recommend_outfit] ✓ get_personalized_outfit_recommendations() completed in 2.45s | returned 2 category group(s)
[API:recommend_outfit] ✓ Cleaned up temp person image: C:\Temp\img_12345.jpg
[API:recommend_outfit] → Response structure:
[API:recommend_outfit] 1. Category=Upper-body | products=8
[API:recommend_outfit] 2. Category=Lower-body | products=7
[API:recommend_outfit] ✓ Final response: 2 category(ies) with 15 total product(s)
```

### **DEBUG Level (Detailed products)**
```
[API:recommend_outfit]   ├─ Product 1: id=123 | name="Áo thun cotton form rộng basic tối giản" | price=150000 | rating=4.8 | shop="ModernStyle"
[API:recommend_outfit]   ├─ Product 2: id=124 | name="Áo sơ mi trắng công sở basic tối giản" | price=250000 | rating=4.5 | shop="OfficialStore"
[API:recommend_outfit]   ├─ Product 3: id=125 | name="Áo len oversize nâu nhạt basic tối giản" | price=320000 | rating=4.6 | shop="FashionHouse"
[API:recommend_outfit]   └─ ... và 5 sản phẩm khác
```

### **ERROR Level (Failures)**
```
[API:recommend_outfit] ✗ Validation failed: person_image_url is required (None)
[API:recommend_outfit] ✗ Failed to download person image: ConnectionError: ...
[API:recommend_outfit] ✗ get_personalized_outfit_recommendations() failed after 5.20s | error: Database connection timeout
[API:recommend_outfit] ✗ No results returned
```

---

## 🎯 Key Takeaways

| Step | Return Type | Example |
|------|-------------|---------|
| get_top_3_style_by_user_id() | List[UserStyle] | [UserStyle(style_id="minimalist"), ...] |
| analyze_person_image() | Dict | {body_type: "slim", skin_tone: "warm"} |
| generate_dynamic_garment_des() | Tuple[str, str] | ("Quần jean xanh đậm", "Lower-body") |
| run_parallel_searches() | List[CapturedData] | [CapturedData(...), CapturedData(...)] |
| rank_products_with_llm_stream() | AsyncIterator[CapturedData] | yields top N products |
| **Final Response** | **List[PersonalizedRecommendationResponse]** | **[{category: "Upper-body", products: [...]}, ...]** |

---

## 🔧 Error Handling

```
┌─ request validation fails
│  └─ HTTPException(400, "person_image_url là bắt buộc")
│
├─ image download fails
│  └─ HTTPException(400, "Failed to download person image: ...")
│
├─ service function fails
│  └─ [ERROR LOG] + raise (re-raise exception)
│     └─ HTTPException(500, "Internal Server Error")
│
└─ no results found
   └─ HTTPException(404, "Không tìm thấy sản phẩm phù hợp")
```


