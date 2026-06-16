import json

from google.adk.agents import LlmAgent
from google.genai import types

from app.schema.recommendation_schemas import FinalSummaryResponse
from app.utils.load_instruction_from_file import load_instruction_from_file
from app.utils.request_model_service import _build_user_contents
from app.utils.fallback_service import (
    generate_stream_with_fallback_async,
    generate_with_fallback_async,
    run_llm_agent_with_fallback,
)


# Giữ reference để import cho các module khác nếu cần đọc config
FINAL_SUMMARY_INSTRUCTION = load_instruction_from_file("prompts/interactive_agent.md")

final_summary_agent = LlmAgent(
    name="FinalSummaryAgent",
    model="gemini-2.5-flash",
    instruction=FINAL_SUMMARY_INSTRUCTION,
    output_schema=FinalSummaryResponse,  # ADK tự động ép Pydantic schema
    output_key="final_summary" # Tự động lưu vào memory session
)

async def generate_final_summary_stream(prompt: str) -> dict:
    # Chạy với fallback qua MODELS_TO_TRY nếu model chính lỗi 503/429...
    output = await run_llm_agent_with_fallback(
        name="FinalSummaryAgent",
        instruction=FINAL_SUMMARY_INSTRUCTION,
        prompt=prompt,
        output_schema=FinalSummaryResponse,
        output_key="final_summary",
    )
    return output.model_dump()