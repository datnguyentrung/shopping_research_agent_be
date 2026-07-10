import json
import logging
from typing import AsyncGenerator
from google.genai import types
from google.adk.agents import LlmAgent
import base64
from app.services.agent_ops.decorators import trace, agent, operation, tool
from app.core.llm_models import MODELS_TO_TRY
from app.services.agent_ops.chat_context import apply_agentops_wrapper_span_attributes
from app.services.agent_ops.token_usage_normalizer import set_agentops_llm_usage_from_response
from app.utils.request_model_service import get_client, get_client_cloud

# Danh sách các mã lỗi liên quan đến quá tải mạng/hết Quota để kích hoạt Fallback
RETRY_ERRORS = ["503", "UNAVAILABLE", "529", "429", "RESOURCE_EXHAUSTED"]
logger = logging.getLogger(__name__)


def _is_retryable_error(error: Exception) -> bool:
    """Check if the error is retryable (overloaded / quota / unavailable)."""
    error_msg = str(error)
    return any(err in error_msg for err in RETRY_ERRORS)

def _safe_json_loads(json_str: str, default_val: dict) -> dict:
    """Helper: Parse JSON an toàn, cắt bỏ các markdown code block thừa nếu có."""
    try:
        cleaned_str = json_str.replace("```json", "").replace("```", "").strip()
        return json.loads(cleaned_str)
    except Exception as e:
        print(f"[Warning] Parse JSON thất bại: {e}")
        return default_val

def _save_binary_file(file_name, data):
    f = open(file_name, "wb")
    f.write(data)
    f.close()
    print(f"File saved to to: {file_name}")


@tool(name="GeminiFallbackModel")
async def generate_with_fallback_async(
        contents: list,
        config: types.GenerateContentConfig,
) -> str:
    """
    Sử dụng cho các tác vụ trả về 1 cục Text hoặc JSON (Không stream).
    """
    apply_agentops_wrapper_span_attributes(
        tool_name="GeminiFallbackModel",
        operation_name="GeminiFallbackModel",
    )
    client = get_client()

    for model in MODELS_TO_TRY:
        try:
            # Lưu ý: Dùng generate_content thay vì stream cho output dạng JSON
            response = await client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )
            try:
                set_agentops_llm_usage_from_response(
                    response,
                    model=model,
                    provider="gemini",
                )
            except Exception as usage_err:
                logger.warning(
                    "[AgentOps] Failed to attach Gemini usage for model %s: %s",
                    model,
                    usage_err,
                    exc_info=True,
                )
            return response.text

        except Exception as e:
            error_msg = str(e)
            print(f"-> [Chi tiết lỗi của {model}]: {error_msg}")

            if any(err in error_msg for err in RETRY_ERRORS):
                print(f"[Warning] Model '{model}' lỗi (Quá tải/Hết Quota). Đang chuyển sang model tiếp theo...")
                continue

            print(f"[Error] Lỗi nghiêm trọng từ '{model}': {error_msg}")
            raise e

    raise RuntimeError("Tất cả các model trong MODELS_TO_TRY đều thất bại hoặc hết Quota.")


@tool(name="GeminiFallbackStreamModel")
async def generate_stream_with_fallback_async(
        contents: list,
        config: types.GenerateContentConfig,
) -> AsyncGenerator[str, None]:
    """
    Sử dụng cho các tác vụ cần stream Text ra UI (ví dụ: Final Summary).
    """
    apply_agentops_wrapper_span_attributes(
        tool_name="GeminiFallbackStreamModel",
        operation_name="GeminiFallbackStreamModel",
    )
    client = get_client()

    for model in MODELS_TO_TRY:
        try:
            stream = await client.aio.models.generate_content_stream(
                model=model,
                contents=contents,
                config=config,
            )
            async for chunk in stream:
                try:
                    set_agentops_llm_usage_from_response(
                        chunk,
                        model=model,
                        provider="gemini",
                    )
                except Exception as usage_err:
                    logger.warning(
                        "[AgentOps] Failed to attach Gemini stream usage for model %s: %s",
                        model,
                        usage_err,
                        exc_info=True,
                    )
                if text := getattr(chunk, "text", None):
                    yield text
            return  # Tr??? v??? th??nh c??ng -> Tho??t generator
            return  # Trả về thành công -> Thoát generator

        except Exception as e:
            error_msg = str(e)
            print(f"-> [Chi tiết lỗi của {model}]: {error_msg}")

            if any(err in error_msg for err in RETRY_ERRORS):
                print(f"[Warning] Model '{model}' lỗi (Quá tải/Hết Quota). Đang chuyển sang model tiếp theo...")
                continue

            print(f"[Error] Lỗi nghiêm trọng từ '{model}': {error_msg}")
            raise e

    # Nếu chạy hết vòng lặp mà vẫn lỗi
    yield "\n\n*Hệ thống đang quá tải, không thể xử lý yêu cầu lúc này. Bạn vui lòng thử lại sau nhé!*"


async def run_llm_agent_with_fallback(
        name: str,
        instruction: str,
        prompt: str,
        tools: list | None = None,
        before_tool_callback=None,
        output_schema=None,
        output_key: str | None = None,
        models: list[str] | None = None,
) -> object:
    """
    Chạy LlmAgent với cơ chế fallback qua nhiều model.

    Khi 1 model lỗi 503/UNAVAILABLE/429/... sẽ tự động thử model tiếp theo
    trong MODELS_TO_TRY cho đến khi thành công hoặc hết danh sách.

    Returns:
        response.output của LlmAgent chạy thành công đầu tiên.
    """
    models_to_try = models or MODELS_TO_TRY

    for model in models_to_try:
        try:
            logger.info(f"[Fallback] Đang thử model '{model}' cho agent '{name}'...")

            agent = LlmAgent(
                name=name,
                model=model,
                instruction=instruction,
                tools=tools or [],
                before_tool_callback=before_tool_callback,
                output_schema=output_schema,
                output_key=output_key,
            )

            response = await agent.run(prompt=prompt)
            logger.info(f"[Fallback] Model '{model}' thành công cho agent '{name}'.")
            return response.output

        except Exception as e:
            error_msg = str(e)
            logger.warning(f"[Fallback] Model '{model}' thất bại cho agent '{name}': {error_msg}")

            if _is_retryable_error(e):
                logger.info(f"[Fallback] Lỗi retryable '{model}'. Chuyển sang model tiếp theo...")
                continue

            # Lỗi nghiêm trọng (prompt lỗi, schema lỗi...) -> raise ngay
            logger.error(f"[Fallback] Lỗi nghiêm trọng từ '{model}': {error_msg}")
            raise e

    raise RuntimeError(
        f"Tất cả {len(models_to_try)} model đều thất bại cho agent '{name}'. "
        "Hệ thống đang quá tải hoặc hết quota."
    )



