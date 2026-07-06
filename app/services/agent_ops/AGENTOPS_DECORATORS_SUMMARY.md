# AgentOps Decorators Summary

Tài liệu này tổng kết cách AgentOps đã được gắn vào codebase theo hướng tối thiểu, an toàn và dễ rollback.

## Mục tiêu

- Theo dõi workflow AI bằng AgentOps.
- Giữ dashboard dễ đọc theo tầng `Trace -> Agent -> Operation -> Tool`.
- Không gắn decorator tràn lan vào helper nhỏ hoặc logic format/parse thuần túy.
- Không đổi business logic và không đổi response schema API.

## Điểm init AgentOps

- AgentOps chỉ được init một lần tại entrypoint của app.
- File thực thi: [`main.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/main.py)
- Cách init:

```python
if settings.AGENTOPS_API_KEY:
    agentops.init(settings.AGENTOPS_API_KEY, auto_start_session=False)
```

- Nguồn API key:
  - `settings.AGENTOPS_API_KEY`
  - Không hardcode key
  - Không log key

## Cấu trúc decorator đã gắn

### Trace

Trace được dùng cho workflow lớn, đại diện cho một lần xử lý hoàn chỉnh của user request.

- [`app/api/chat_routes.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/api/chat_routes.py)
  - `@trace(name="ShoppingChatWorkflow")`
  - Bọc workflow `/chat` theo kiểu SSE.
  - Do `/chat` là async generator, trace được đặt lên một async workflow wrapper để AgentOps tạo full trace thay vì chỉ span generator.

### Agent

Agent được dùng cho class/component có trách nhiệm điều phối riêng.

- [`app/agents/adk_orchestrator.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/agents/adk_orchestrator.py)
  - `@agent(name="ShoppingOrchestratorAgent")`
  - Gắn lên factory `create_orchestrator_agent(model)` vì đây là điểm tạo agent điều phối chính.

### Operation

Operation được dùng cho các bước nghiệp vụ lớn bên trong workflow.

- [`app/api/chat_routes.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/api/chat_routes.py)
  - `@operation(name="RunShoppingOrchestrator")`
  - `@operation(name="StreamOrchestratorEvents")`
- [`app/shopping_flow/handlers/initial.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/shopping_flow/handlers/initial.py)
  - `@operation(name="AnalyzeAndCategorizeRequest")`
  - `@operation(name="SearchAndRankProducts")`
- [`app/shopping_flow/handlers/category_drilldown.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/shopping_flow/handlers/category_drilldown.py)
  - `@operation(name="HandleCategoryDrilldown")`
- [`app/shopping_flow/handlers/questionnaire.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/shopping_flow/handlers/questionnaire.py)
  - `@operation(name="HandleQuestionnaireAnswers")`
- [`app/shopping_flow/handlers/product_swipe.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/shopping_flow/handlers/product_swipe.py)
  - `@operation(name="ProcessProductSwipeFastPath")`
  - `@operation(name="HandleProductSwipeAction")`
- [`app/shopping_flow/phase_utils.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/shopping_flow/phase_utils.py)
  - `@operation(name="SearchFilterRankAndCacheProducts")`
- [`app/services/search/search_service.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/search/search_service.py)
  - `@operation(name="RunParallelProductSearches")`
- [`app/services/search/reranker_service.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/search/reranker_service.py)
  - `@operation(name="RankProductsWithLLM")`
- [`app/shopping_flow/final_summary.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/shopping_flow/final_summary.py)
  - `@operation(name="GenerateFinalShoppingSummary")`

### Tool

Tool được dùng cho các công cụ lấy dữ liệu, gọi model, gọi API, hoặc thực hiện side effect quan trọng.

- [`app/shopping_flow/phase_utils.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/shopping_flow/phase_utils.py)
  - `@tool(name="CategoryAttributeLookup", cost=0.0)`
  - `@tool(name="CategoryChildrenLookup", cost=0.0)`
- [`app/services/search/serper_search.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/search/serper_search.py)
  - `@tool(name="SerperShoppingSearch", cost=0.0)`
- [`app/services/search/vertex_search.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/search/vertex_search.py)
  - `@tool(name="VertexProductSearch", cost=0.0015)`
- [`app/services/search/reranker_service.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/search/reranker_service.py)
  - `@tool(name="ProductRankingModel", cost=0.0)`
- [`app/ml_services/query_category_classifier.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/ml_services/query_category_classifier.py)
  - `@tool(name="QueryCategoryClassifierModel", cost=0.0)`
- [`app/ml_services/google_translate.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/ml_services/google_translate.py)
  - `@tool(name="GoogleTranslateService", cost=0.0)`
- [`app/services/llm/analyze_dislike_reason_service.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/llm/analyze_dislike_reason_service.py)
  - `@tool(name="DislikeReasonAnalyzerModel", cost=0.0)`
- [`app/services/llm/generate_final_summary_stream_service.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/llm/generate_final_summary_stream_service.py)
  - `@tool(name="FinalSummaryModel", cost=0.0)`
- [`app/utils/fallback_service.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/utils/fallback_service.py)
  - `@tool(name="GeminiFallbackModel", cost=0.0)`
  - `@tool(name="GeminiFallbackStreamModel", cost=0.0)`

## Những file không gắn decorator

Không gắn decorator vào helper nhỏ, formatter, parser hoặc các hàm chỉ đổi định dạng dữ liệu.

Ví dụ:

- `_normalize_to_snake_case`
- `parse_protobuf_data`
- `clean_vnd_price`
- `_build_user_contents`
- `_safe_json_loads`

## Lý do giữ phạm vi nhỏ

- Giảm nhiễu trên dashboard.
- Giữ trace tập trung vào workflow chính thay vì mọi helper lặt vặt.
- Dễ rollback vì phần thay đổi chủ yếu là import và decorator, không đụng logic nghiệp vụ.

## Kết quả kiểm thử thực tế

- `python -m compileall main.py app` đã pass.
- `GET /` đã trả `200`.
- `POST /chat` đã chạy thực tế và trả SSE đúng schema:
  - `a2ui_session_init`
  - `error`
  - `[DONE]`
- AgentOps log đã ghi nhận trace cho workflow `ShoppingChatWorkflow`.

## Lưu ý runtime

- Request `/chat` hiện vẫn có thể fail ở lớp model phía Google/Gemini nếu API key không hợp lệ hoặc môi trường runtime không cấp đúng key.
- Đây là lỗi upstream của model call, không phải lỗi AgentOps instrumentation.
- AgentOps trace vẫn được tạo và có thể xem trong dashboard khi request đi qua workflow.

## File liên quan

- [`app/services/agent_ops/agent_ops.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/services/agent_ops/agent_ops.py)
- [`main.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/main.py)
- [`app/api/chat_routes.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/api/chat_routes.py)
- [`app/agents/adk_orchestrator.py`](D:/Thuc_tap_MB/Shopping_Research_Agent/shopping_research_agent_be/app/agents/adk_orchestrator.py)
