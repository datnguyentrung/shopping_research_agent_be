# Prompt: Tái cấu trúc project Shopping Research Agent

> **Cách dùng:** Copy toàn bộ nội dung trong khối `---` bên dưới và paste vào Claude Code / Claude AI để yêu cầu tái cấu trúc project.

---

## Nhiệm vụ: Tái cấu trúc project Shopping Research Agent

Tôi có một dự án AI backend (FastAPI + Google ADK) và muốn bạn phân tích, đề xuất, và thực hiện việc tái cấu trúc file/folder cho chuẩn với best practices của các dự án AI chuyên nghiệp (tham khảo Google ADK, LangChain, hoặc các công ty như Google, OpenAI).

### Project hiện tại

Dự án nằm tại: `shopping_research_agent_be/`

**Cấu trúc hiện tại** (đọc file `project-structure.md` để xem chi tiết):

```
shopping_research_agent_be/
├── main.py
├── app/
│   ├── agents/              # 1 file: adk_orchestrator.py
│   ├── api/                 # 5 routes files
│   ├── core/
│   │   ├── config/          # settings.py, data.py
│   │   ├── database.py, neo4j_client.py, llm_models.py, security.py, artifacts.py
│   │   └── shopping_flow/  # handlers/, final_summary.py, phase_utils.py...
│   ├── entities/            # 6 ORM models
│   ├── memory/              # session_store.py, adk_state.py
│   ├── models/              # ui_chunks.py (Pydantic)
│   ├── prompts/             # 4 markdown prompts
│   ├── repositories/        # 7 repository files
│   ├── schema/              # 5 schema files
│   ├── scripts/             # 2 scripts
│   ├── services/            # search, reranker, redis, style_scoring...
│   │   ├── lite_llm/        # 5 LLM service files
│   │   ├── graph/            # 2 graph service files
│   │   └── virtual_try_on/  # 5 VTO service files
│   ├── tools/               # 2 ADK tools
│   └── utils/               # helpers + training_model/ (11 files ML pipeline)
├── data/                    # CSV, JSON, dataset
├── requirements.txt
└── README.md
```

---

### Yêu cầu cụ thể

#### 1. Phân tích vấn đề trước

Chỉ ra những chỗ "bừa" hoặc chưa chuẩn trong cấu trúc hiện tại. So sánh với các reference project chuẩn (Google ADK samples, LangChain project template, hoặc AI startup best practices).

**Vấn đề tôi đã nhận thấy (bạn hãy xác nhận hoặc bổ sung):**

| # | Vấn đề | Ghi chú |
|---|--------|---------|
| 1 | `app/utils/training_model/` chứa 11+ files ML pipeline — không phải "utils" | Chuyển ra `ml/` hoặc `training/` ở root level |
| 2 | `app/models/` chỉ có `ui_chunks.py` (Pydantic) — dễ nhầm với ORM models | Gộp vào `app/schema/` hoặc đổi tên cho rõ ràng |
| 3 | `app/core/` chứa quá nhiều thứ: config, DB, security, LLM, shopping_flow | Tách thành các module nhỏ hơn |
| 4 | `app/scripts/` nằm trong `app/` — scripts không phải runtime code | Chuyển ra `scripts/` ở root |
| 5 | `app/memory/` chỉ có 2 files — chức năng liên quan agent state | Có thể gộp vào `agents/` hoặc đổi tên thành `state/` |
| 6 | VTO (Virtual Try-On) trải dài: route + service + schema — không gom nhóm theo feature | Tạo feature-based module hoặc nhóm theo domain |
| 7 | `app/schema/` (singular) vs `app/entities/` vs `app/models/` — naming inconsistent | Chuẩn hóa naming convention |
| 8 | Prompts thiếu tổ chức theo agent/flow | Nhóm theo agent name hoặc theo shopping flow phase |

#### 2. Đề xuất cấu trúc mới

Áp dụng các nguyên tắc sau:

**a. Separation of Concerns (SoC):**
- Tách biệt rõ: API Layer → Service Layer → Data Layer → Domain Layer
- Business logic KHÔNG nằm trong routes, KHÔNG nằm trong utils
- Utils chỉ chứa pure helper functions (không business logic)

**b. Domain-driven grouping:**
- Nhóm file theo domain/feature thay vì chỉ theo technical layer
- Ví dụ: Tất cả thứ liên quan "Virtual Try-On" (route + service + schema) nên nằm gần nhau
- Tất cả thứ liên quan "Shopping Flow" nên gom thành 1 module riêng
- Tất cả thứ liên quan "Search" nên gom lại (serper_search, vertex_search, search_service, reranker)

**c. Áp dụng standards từ AI projects chuyên nghiệp:**

- **Agents (Google ADK pattern):**
  - Tách riêng: agent definitions, agent configs, agent tools
  - Google ADK khuyến nghị: mỗi agent có folder riêng chứa agent file + tools + prompts của agent đó
  - Reference: https://google.github.io/adk-docs/

- **Prompts:**
  - Tổ chức theo agent/flow hoặc use-case
  - Nếu có nhiều version, thêm versioning
  - Mỗi prompt nên nằm gần agent sử dụng nó

- **Models & Schemas:**
  - `models/` — SQLAlchemy ORM models (entities)
  - `schemas/` (plural) — Pydantic DTOs cho API request/response
  - Tách rõ 2 khái niệm, không để trùng lặp

- **ML/Training pipeline:**
  - Tách hoàn toàn ra khỏi `app/` runtime code
  - Chuyển vào `ml/` hoặc `training/` ở root level
  - Đây là offline code, không thuộc ứng dụng running

- **Services:**
  - Nhóm theo domain: `services/search/`, `services/llm/`, `services/graph/`, `services/vto/`
  - Mỗi domain service folder có `__init__.py` export rõ ràng

- **Config:**
  - Tập trung tất cả config: static config, dynamic config, environment config
  - Tách `config/` thành: `settings.py` (env-based) vs `data.py` (static constants)

- **Scripts/CLI:**
  - Chuyển ra `scripts/` ở root level
  - Đây là admin/utility scripts, không phải phần của running application

**d. Naming conventions:**
- Đồng nhất naming: plural/singular cho folders, prefix/suffix conventions
- Sửa những tên file quá dài hoặc inconsistent
- Follow Python naming convention (snake_case cho files, PascalCase cho classes)

#### 3. Thực hiện tái cấu trúc

Sau khi tôi duyệt cấu trúc mới, thực hiện:

1. **Di chuyển file** theo cấu trúc mới đã agreed
2. **Cập nhật TẤT CẢ import statements** trong mọi file bị ảnh hưởng
3. **Cập nhật `project-structure.md`** để reflect cấu trúc mới
4. **Kiểm tra** không bỏ sót file nào, không break import nào
5. **Chạy test** (nếu có) để verify không có regression

#### 4. Output yêu cầu

- Cung cấp cấu trúc mới dạng tree diagram (giống format `project-structure.md` hiện tại)
- Giải thích ngắn gọn từng thay đổi và TẠI SAO thay đổi đó tốt hơn
- Liệt kê mapping: file cũ → file mới (dạng table)
- Liệt kê tất cả các import đã được cập nhật

---

### ⚠️ Constraints

- KHÔNG thay đổi logic code, chỉ di chuyển file và sửa import
- KHÔNG xóa file nào
- Giữ nguyên nội dung file, chỉ đổi đường dẫn
- Ưu tiên cấu trúc mà Google ADK docs khuyến nghị
- Nếu unsure về 1 thay đổi, hãy hỏi trước khi thực hiện

### 📚 References để tham khảo

- Google ADK project structure: https://google.github.io/adk-docs/
- FastAPI best practices: https://fastapi.tiangolo.com/tutorial/bigger-applications/
- LangChain project template structure
- Cookiecutter Data Science pattern (cho ML/Training code)

---
