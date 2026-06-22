import uuid
from google.adk.agents import LlmAgent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.schema.recommendation_schemas import FinalSummaryResponse
from app.utils.load_instruction_from_file import load_instruction_from_file
from app.core.llm_models import MODELS_TO_TRY
from app.utils.fallback_service import _is_retryable_error

# Đọc instruction một lần duy nhất
FINAL_SUMMARY_INSTRUCTION = load_instruction_from_file("prompts/interactive_agent.md")


async def generate_final_summary_object(prompt: str) -> FinalSummaryResponse:
    """
    Sử dụng 100% kiến trúc ADK (Runner + InMemorySession) để ép kiểu Structured Output.
    """
    # 1. Tạo môi trường Session ảo trên RAM (để chạy độc lập, không ghi rác vào PostgreSQL)
    temp_session_service = InMemorySessionService()
    temp_session_id = str(uuid.uuid4())
    await temp_session_service.create_session(
        session_id=temp_session_id,
        app_name="Final_Summary_Task",
        user_id="system",
        state={}
    )

    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    last_error = None

    # 2. Cơ chế Fallback trực tiếp với ADK Runner
    for model in MODELS_TO_TRY:
        try:
            # Khai báo Agent
            agent = LlmAgent(
                name="FinalSummaryAgent",
                model=model,
                instruction=FINAL_SUMMARY_INSTRUCTION,
                output_schema=FinalSummaryResponse,
                output_key="final_summary_data"  # <--- Quan trọng: ADK sẽ lưu Object vào key này trong State
            )

            # Khai báo Runner để khởi chạy Agent
            runner = Runner(
                app_name="Final_Summary_Task",
                agent=agent,
                session_service=temp_session_service
            )

            # 3. Tiêu thụ luồng ADK (Bắt buộc phải lặp hết async generator của Runner)
            async for _ in runner.run_async(session_id=temp_session_id, user_id="system", new_message=content):
                pass

                # 4. Lấy kết quả Pydantic Object đã được ADK tự parse và cất vào State ảo
            temp_session = await temp_session_service.get_session(app_name="Final_Summary_Task",
                                                                  session_id=temp_session_id, user_id="system")

            # Đảm bảo lấy đúng kiểu dictionary của State
            state_dict = temp_session.state if isinstance(temp_session.state, dict) else temp_session.state.to_dict()
            result_data = state_dict.get("final_summary_data")

            if result_data:
                # Nếu ADK đã trả về trực tiếp Object
                if isinstance(result_data, FinalSummaryResponse):
                    return result_data
                # Nếu ADK trả về Dict, ép lại bằng Pydantic
                return FinalSummaryResponse(**result_data)

        except Exception as e:
            print(f"[Fallback] Lỗi ADK Agent với model '{model}': {e}")
            last_error = e
            if _is_retryable_error(e):
                continue
            break  # Lỗi format/schema nghiêm trọng thì không retry nữa

    raise RuntimeError(f"ADK Final Summary thất bại sau khi thử fallback. Lỗi cuối: {last_error}")