# Outfit Recommendation AgentOps Trace

## Trace

- `OutfitRecommendationWorkflow`

## Entry API

- `POST /recommend`
- Handler: `app/api/outfit_recommendation_route.py::recommend_outfit`

## Session And Tags

The workflow uses a stable trace/session key for the SSE request:

- `session_id`: `outfit_{user_id}` or `outfit_guest`
- `agentops.session_id`
- `agentops.session_id_short`
- `agentops.chat.session_id`
- `agentops.chat.session_id_short`
- `session.id`
- `session.id_short`

Main workflow phase:

- `agentops.phase.index`: `5`
- `agentops.phase.name`: `OUTFIT_RECOMMENDATION`
- `agentops.phase.tag`: `5_OUTFIT_RECOMMENDATION`
- `chat.phase`: `5_OUTFIT_RECOMMENDATION`
- `agentops.tags`: `shopping_chat,session:{short_session_id},phase:5_OUTFIT_RECOMMENDATION,workflow:recommend_outfit`

Search/rerank worker phase:

- `agentops.phase.index`: `5.1`
- `agentops.phase.name`: `OUTFIT_RECOMMENDATION_SEARCH`
- `agentops.phase.tag`: `5.1_OUTFIT_RECOMMENDATION_SEARCH`
- `chat.phase`: `5.1_OUTFIT_RECOMMENDATION_SEARCH`

Extra filter attributes:

- `agentops.workflow`: `recommend_outfit`
- `user_id`
- `product_name`
- `outfit.target_category`
- `outfit.search_query`

## Spans

- `OutfitRecommendationWorkflow`
- `StreamOutfitRecommendationEvents`
- `GetPersonalizedOutfitRecommendations`
- `FetchRankedOutfitProducts`
- Existing downstream spans from search/rerank and Gemini fallback helpers.

## LLM Usage

LLM calls under this workflow inherit the context through `ContextVar` and the token normalizer:

- `gen_ai.usage.prompt_tokens`
- `gen_ai.usage.completion_tokens`
- `gen_ai.usage.total_tokens`
- `gen_ai.request.model`
- `gen_ai.system`

Use `agentops.workflow = recommend_outfit` plus `agentops.phase.tag` to filter this flow.
