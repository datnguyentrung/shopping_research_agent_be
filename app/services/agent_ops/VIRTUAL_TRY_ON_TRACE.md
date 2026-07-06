# Virtual Try-On AgentOps Trace

## Traces

- `VirtualTryOnFireWorkflow`
- `VirtualTryOnBackgroundWorkflow`

## Entry API

- `POST /fire`
- Handler: `app/api/virtual_try_on_route.py::fire_vto_request`

The API returns immediately with:

- `request_id`
- `try_on_id`

The heavy work continues in:

- `app/services/virtual_try_on/vto_service.py::run_vto_background_task`

## Session And Tags

The workflow uses `request_id` as the shared session/filter key.

Common attributes:

- `agentops.session_id`: `{request_id}`
- `agentops.session_id_short`
- `agentops.chat.session_id`: `{request_id}`
- `agentops.chat.session_id_short`
- `session.id`: `{request_id}`
- `session.id_short`
- `vto.request_id`
- `vto.try_on_id`
- `vto.product_name`
- `vto.product_url`
- `user_id`

Request phase:

- `agentops.phase.index`: `6`
- `agentops.phase.name`: `VTO_REQUEST`
- `agentops.phase.tag`: `6_VTO_REQUEST`
- `chat.phase`: `6_VTO_REQUEST`

Background phase:

- `agentops.phase.index`: `6.1`
- `agentops.phase.name`: `VTO_BACKGROUND`
- `agentops.phase.tag`: `6.1_VTO_BACKGROUND`
- `chat.phase`: `6.1_VTO_BACKGROUND`

Completed phase:

- `agentops.phase.index`: `6.2`
- `agentops.phase.name`: `VTO_COMPLETED`
- `agentops.phase.tag`: `6.2_VTO_COMPLETED`
- `chat.phase`: `6.2_VTO_COMPLETED`

Error phase:

- `agentops.phase.index`: `6.0`
- `agentops.phase.name`: `VTO_ERROR`
- `agentops.phase.tag`: `6.0_VTO_ERROR`
- `chat.phase`: `6.0_VTO_ERROR`

`agentops.tags` follows this format:

- `shopping_chat,session:{short_request_id},phase:{phase_tag},workflow:fire_vto_request`

Extra completion/error filters:

- `vto.category`
- `vto.result_url`
- `vto.error`

## Spans

Request trace:

- `VirtualTryOnFireWorkflow`
- `CreateVirtualTryOnRecord`

Background trace:

- `VirtualTryOnBackgroundWorkflow`
- `AnalyzeVtoGarment`
- `GenerateVirtualTryOnImage`
- `SaveVirtualTryOnArtifact`
- Existing downstream Gemini fallback spans from garment analysis.

## LLM And Image Generation

Garment analysis goes through the Gemini fallback helper, so token usage is normalized when Gemini usage metadata is available.

OpenRouter image generation is wrapped as `GenerateVirtualTryOnImage`. It is tagged by request/session, but token/image usage depends on the OpenRouter response metadata available from the SDK.

Use `agentops.workflow = fire_vto_request` plus `vto.request_id` to join the request trace and background trace.
