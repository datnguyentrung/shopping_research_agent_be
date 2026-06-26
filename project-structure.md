# Shopping Research Agent - Cấu trúc dự án

```
shopping_research_agent_be/
│
├── main.py                              # Điểm khởi động - FastAPI app, lifespan, middleware
│
├── app/                                 # === SOURCE CODE CHÍNH ===
│   ├── __init__.py
│   │
│   ├── core/                            # === CONFIG & INFRASTRUCTURE ===
│   │   ├── config/                      #   Cấu hình ứng dụng
│   │   │   ├── settings.py              #     Pydantic Settings (env vars, DB, API keys)
│   │   │   └── data.py                  #     Dữ liệu tĩnh (style taxonomy, category mapping)
│   │   ├── database.py                  #   SQLAlchemy async engine, session factory
│   │   ├── neo4j_client.py              #   Client kết nối Neo4j Graph Database
│   │   ├── security.py                  #   JWT decode, xác thực người dùng (Supabase Auth)
│   │   ├── llm_models.py               #   Danh sách LLM model config + fallback order
│   │   └── artifacts.py                 #   Custom ADK artifact service (Supabase Storage)
│   │
│   ├── api/                             # === API ROUTES ===
│   │   ├── chat_routes.py               #   Chatbot streaming SSE endpoint
│   │   ├── session_route.py             #   Quản lý phiên làm việc (session CRUD)
│   │   ├── outfit_recommendation_route.py # API gợi ý trang phục phối outfit
│   │   ├── virtual_try_on_route.py      #   API thử đồ ảo đồng bộ (HTTP)
│   │   └── websocket_vto_route.py       #   API thử đồ ảo realtime (WebSocket)
│   │
│   ├── schemas/                         # === PYDANTIC DTOs (request/response models) ===
│   │   ├── ui_chunks.py                 #   Streaming chunks: ChatRequest, MessageChunk, A2UIChunk...
│   │   ├── product_schemas.py           #   Sản phẩm: CapturedData, ShopInfo, TierVariation
│   │   ├── session_schema.py            #   Session: SessionState, SessionResponse, Answer
│   │   ├── page_schema.py               #   Phân trang: PageResponse[T]
│   │   ├── recommendation_schemas.py    #   Gợi ý: ProductCategory, FinalSummaryResponse
│   │   └── virtual_schemas.py           #   Thử đồ ảo: VirtualTryOnSchema
│   │
│   ├── entities/                        # === SQLALCHEMY ORM MODELS ===
│   │   ├── user.py                      #   Bảng người dùng
│   │   ├── category.py                  #   Bảng danh mục sản phẩm
│   │   ├── attribute.py                 #   Bảng thuộc tính sản phẩm
│   │   ├── category_attribute.py        #   Bảng liên kết danh mục-thuộc tính (N-N)
│   │   ├── user_style.py                #   Bảng phong cách người dùng
│   │   └── virtual_try_on.py            #   Bảng lịch sử thử đồ ảo
│   │
│   ├── repositories/                    # === DATA ACCESS LAYER ===
│   │   ├── base.py                      #   BaseRepository CRUD operations chung
│   │   ├── user_repository.py           #   Repo người dùng
│   │   ├── category_repository.py       #   Repo danh mục
│   │   ├── category_attribute_repository.py # Repo liên kết danh mục-thuộc tính
│   │   ├── attribute_repository.py      #   Repo thuộc tính sản phẩm
│   │   ├── user_style_repository.py     #   Repo phong cách người dùng
│   │   └── virtual_try_on_repository.py #   Repo thử đồ ảo
│   │
│   ├── services/                        # === BUSINESS LOGIC LAYER ===
│   │   ├── redis_service.py             #   Redis cache singleton
│   │   ├── supabase_storage_service.py  #   Upload file lên Supabase Storage
│   │   ├── style_scoring_service.py     #   Tính điểm phong cách user
│   │   │
│   │   ├── search/                      #   --- Domain: Tìm kiếm sản phẩm ---
│   │   │   ├── search_service.py        #     Orchestrator: tìm kiếm song song Serper + Vertex
│   │   │   ├── serper_search.py         #     Serper Google Shopping API wrapper
│   │   │   ├── vertex_search.py         #     Vertex AI Discovery Engine wrapper
│   │   │   └── reranker_service.py      #     Xếp hạng sản phẩm bằng LLM (streaming)
│   │   │
│   │   ├── graph/                       #   --- Domain: Neo4j Knowledge Graph ---
│   │   │   ├── graph_tracking_service.py #    Theo dõi hành vi user trên đồ thị
│   │   │   └── graph_analytics_service.py #   Collaborative filtering batch job
│   │   │
│   │   ├── llm/                         #   --- Domain: LLM generation services ---
│   │   │   ├── intent_analyzer_service.py #     Phân tích ý định người dùng
│   │   │   ├── garment_analyzer_service.py #   Phân tích chi tiết trang phục (vision)
│   │   │   ├── generate_final_summary_stream_service.py # Tóm tắt cuối (streaming)
│   │   │   ├── generate_optimized_search_query_service.py # Sinh câu tìm kiếm tối ưu
│   │   │   └── analyze_dislike_reason_service.py # Phân tích lý do từ chối sản phẩm
│   │   │
│   │   └── virtual_try_on/              #   --- Domain: Virtual Try-On ---
│   │       ├── vto_service.py           #     Service chính: điều phối VTO pipeline
│   │       ├── vto_ws_manager.py         #     WebSocket manager realtime progress
│   │       ├── idm_vton_service.py       #     Mô hình IDM-VTON integration
│   │       ├── ootd_service.py           #     Mô hình OOTDiffusion integration
│   │       └── personalized_recommendation_service.py # Gợi ý outfit cá nhân hóa
│   │
│   ├── agents/                          # === GOOGLE ADK AGENTS ===
│   │   ├── adk_orchestrator.py          #   Shopping Orchestrator LlmAgent + FunctionTools
│   │   ├── state.py                     #   ShoppingState TypedDict cho ADK session
│   │   └── session_store.py             #   ADK DatabaseSessionService (PostgreSQL)
│   │
│   ├── shopping_flow/                   # === SHOPPING STATE MACHINE ===
│   │   ├── phase_utils.py               #   Helper chuyển pha, search, questionnaire
│   │   ├── product_filters.py           #   Lọc sản phẩm theo giá/budget
│   │   ├── progress_queue.py            #   Progress tracking realtime (ContextVar)
│   │   ├── ui_chunks.py                 #   Builder product card UI chunks
│   │   ├── final_summary.py             #   Tóm tắt cuối cùng (streaming)
│   │   └── handlers/                    #   ADK FunctionTool handlers cho từng pha
│   │       ├── initial.py               #     Pha khởi động: phân tích, dịch, tìm kiếm
│   │       ├── category_drilldown.py    #     Pha khoan sâu danh mục
│   │       ├── questionnaire.py         #     Pha khảo sát sở thích
│   │       └── product_swipe.py         #     Pha vuốt sản phẩm (thích/không thích)
│   │
│   ├── ml_services/                     # === ML INFERENCE SERVICES ===
│   │   ├── query_category_classifier.py #   RoBERTa + LLM fallback classifier
│   │   └── google_translate.py          #   Google Translate v2 API wrapper
│   │
│   ├── prompts/                         # === PROMPT TEMPLATES ===
│   │   ├── intent_analyzer.md           #   Prompt phân tích ý định người dùng
│   │   ├── interactive_agent.md        #   Prompt agent tư vấn mua sắm
│   │   ├── vision_agent.md             #   Prompt agent phân tích hình ảnh
│   │   └── analyze_dislike_reason.md    #   Prompt phân tích lý do từ chối
│   │
│   └── utils/                           # === GENERAL UTILITIES ===
│       ├── trace_log.py                 #   Trace logging, before_tool_callback
│       ├── load_instruction_from_file.py #   Nạp prompt markdown
│       ├── request_model_service.py     #   GenAI client builder, retry helpers
│       ├── fallback_service.py           #   LLM fallback với MODELS_TO_TRY
│       ├── download_image_from_url.py   #   HTTPX image downloader
│       ├── sanitize_and_standardize_image.py # PIL image sanitizer
│       └── time_to_live_utils.py        #   TTL helpers
│
├── scripts/                             # === ADMIN / UTILITY SCRIPTS ===
│   ├── generate_outfit_rules.py         # Sinh outfit pairing rules bằng Gemini
│   └── sync_to_neo4j.py                 # Đồng bộ dữ liệu từ CSV vào Neo4j
│
├── ml_pipeline/                         # === ML TRAINING PIPELINE (offline) ===
│   ├── config/                          #   Cấu hình training
│   │   ├── category_synonym_dict.json   #     Từ điển đồng nghĩa danh mục
│   │   ├── pipeline_config.json          #     Cấu hình pipeline training
│   │   └── synonyms.json                #     Từ điển đồng nghĩa tổng hợp
│   ├── config_loader.py                 #   Load cấu hình JSON
│   ├── train_model.py                   #   Fine-tuning RoBERTa classifier
│   ├── generate_training_data.py        #   Sinh dữ liệu training tự động (Flashtext + LLM)
│   ├── augmentor.py                     #   Text augmentation (synonym, permutation)
│   ├── augment_with_gemini.py            #   Nâng cấp dữ liệu bằng Gemini
│   ├── llm_fallback_classifier.py        #   Phân loại bằng LLM khi model offline
│   ├── process_data.py                  #   Tiền xử lý + cân bằng dataset
│   ├── read_file.py                     #   Đọc và visualize dữ liệu
│   ├── add_data.py                      #   Thêm dữ liệu mới vào tập training
│   └── check_training_data.py            #   Kiểm tra chất lượng dữ liệu
│
├── data/                                # === DỮ LIỆU TĨNH ===
│   ├── category.csv                     # Danh sách danh mục sản phẩm
│   ├── category_keyword_mapping.json     # Mapping từ khóa → danh mục
│   ├── style_taxonomy.json              # Phân loại phong cách thời trang
│   ├── outfit_rules_generated.json      # Rules phối trang phục đã sinh
│   ├── session.json                     # Dữ liệu mẫu session
│   └── meta_Clothing_Shoes_and_Jewelry.jsonl.gz # Dataset sản phẩm Amazon
│
├── requirements.txt                     # Dependencies Python
└── README.md                            # Tài liệu dự án
```

## Kiến trúc tổng quan

```
┌─────────────────────────────────────────────────────────────┐
│                        API Layer (FastAPI)                  │
│                      app/api/*.py (routes)                   │
├─────────────────────────────────────────────────────────────┤
│                    Agents (Google ADK)                       │
│              app/agents/ (orchestrator, state)                │
├─────────────────────────────────────────────────────────────┤
│                  Shopping Flow (State Machine)                │
│     app/shopping_flow/ (handlers, phases, progress)          │
├─────────────────────────────────────────────────────────────┤
│                    Service Layer (Business Logic)              │
│   app/services/search/ | graph/ | llm/ | virtual_try_on/     │
├─────────────────────────────────────────────────────────────┤
│                ML Services (Inference)                        │
│                app/ml_services/ (classifier, translate)       │
├─────────────────────────────────────────────────────────────┤
│                  Repository Layer (Data Access)              │
│                app/repositories/*.py                          │
├─────────────────────────────────────────────────────────────┤
│                Domain Models (ORM + DTOs)                     │
│              app/entities/ | app/schemas/                     │
├─────────────────────────────────────────────────────────────┤
│                Core Infrastructure                           │
│      app/core/ (config, database, neo4j, security)           │
├─────────────────────────────────────────────────────────────┤
│         Utilities | Prompts | ML Pipeline (offline)          │
│    app/utils/ | app/prompts/ | ml_pipeline/ | scripts/       │
└─────────────────────────────────────────────────────────────┘
```

## Tóm tắt các thay đổi so với cấu trúc cũ

| Thay đổi | Old | New |
|----------|-----|-----|
| ML training pipeline | `app/utils/training_model/` | `ml_pipeline/` (root) |
| Admin scripts | `app/scripts/` | `scripts/` (root) |
| Shopping flow | `app/core/shopping_flow/` | `app/shopping_flow/` (top-level) |
| Agent state | `app/memory/` | `app/agents/` (gộp) |
| Pydantic DTOs | `app/models/` + `app/schema/` | `app/schemas/` (gộp) |
| ML inference | `app/tools/` | `app/ml_services/` |
| LLM services | `app/services/lite_llm/` | `app/services/llm/` |
| Search services | flat trong `app/services/` | `app/services/search/` |
| Bug fix | `from app.models.attribute` | `from app.entities.attribute` |
