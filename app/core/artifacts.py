from typing import Optional

from google.adk.artifacts.base_artifact_service import ArtifactVersion
from google.genai import types
from app.services.supabase_storage_service import upload_base64_to_supabase
import base64
from google.adk.artifacts import BaseArtifactService


class SupabaseArtifactService(BaseArtifactService):
    async def load_artifact(self, *, app_name: str, user_id: str, filename: str, session_id: Optional[str] = None,
                            version: Optional[int] = None) -> Optional[types.Part]:
        pass

    async def list_artifact_keys(self, *, app_name: str, user_id: str, session_id: Optional[str] = None) -> list[str]:
        pass

    async def delete_artifact(self, *, app_name: str, user_id: str, filename: str,
                              session_id: Optional[str] = None) -> None:
        pass

    async def list_versions(self, *, app_name: str, user_id: str, filename: str, session_id: Optional[str] = None) -> \
    list[int]:
        pass

    async def list_artifact_versions(self, *, app_name: str, user_id: str, filename: str,
                                     session_id: Optional[str] = None) -> list[ArtifactVersion]:
        pass

    async def get_artifact_version(self, *, app_name: str, user_id: str, filename: str,
                                   session_id: Optional[str] = None, version: Optional[int] = None) -> Optional[
        ArtifactVersion]:
        pass

    def __init__(self, bucket_name: str = "vto_results"):
        super().__init__()
        self.bucket_name = bucket_name

    # Thêm *args và **kwargs để lỡ ADK có truyền thêm (app_name, user_id, session_id...) thì code cũng không bị sập
    async def save_artifact(self, filename: str = "", artifact: types.Part = None, *args, **kwargs) -> types.Part:
        # Bắt fallback nếu ADK tự gọi và đẩy param vào args/kwargs
        actual_filename = kwargs.get('filename', filename)
        actual_artifact = kwargs.get('artifact', artifact)

        # Lấy data bytes từ ADK Part và ném cho logic Supabase upload cũ
        base64_data = base64.b64encode(actual_artifact.inline_data.data).decode('utf-8')
        data_uri = f"data:{actual_artifact.inline_data.mime_type};base64,{base64_data}"

        # Upload và lấy URL
        public_url = await upload_base64_to_supabase(
            folder_path="",
            base64_data_uri=data_uri,
            bucket_name=self.bucket_name
        )

        return types.Part.from_uri(
            file_uri=public_url,
            mime_type=actual_artifact.inline_data.mime_type
        )


artifact_service = SupabaseArtifactService()