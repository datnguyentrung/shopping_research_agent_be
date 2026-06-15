import json

from google.adk.agents import LlmAgent
from google.genai import types

from app.schema.recommendation_schemas import FinalSummaryResponse
from app.utils.load_instruction_from_file import load_instruction_from_file
from app.utils.request_model_service import _build_user_contents
from app.utils.fallback_service import generate_stream_with_fallback_async, generate_with_fallback_async


final_summary_agent = LlmAgent(
    name="FinalSummaryAgent",
    model="gemini-2.5-flash",
    instruction=load_instruction_from_file("prompts/interactive_agent.md"),
    output_schema=FinalSummaryResponse,  # ADK tự động ép Pydantic schema
    output_key="final_summary" # Tự động lưu vào memory session
)

async def generate_final_summary_stream(prompt: str) -> dict:
    # LLMAgent của ADK tự xử lý parsing và stream validation
    response = await final_summary_agent.run(prompt=prompt)
    return response.output.model_dump()