from google.genai import types
from app.services.supabase_storage_service import upload_base64_to_supabase
import base64


class SupabaseArtifactService:
    def __init__(self, bucket_name: str = "vto_results"):
        self.bucket_name = bucket_name

    async def save_artifact(self, filename: str, artifact: types.Part) -> types.Part:
        # Lấy data bytes từ ADK Part và ném cho logic Supabase upload cũ
        base64_data = base64.b64encode(artifact.inline_data.data).decode('utf-8')
        data_uri = f"data:{artifact.inline_data.mime_type};base64,{base64_data}"

        # Upload và lấy URL
        public_url = await upload_base64_to_supabase(
            folder_path="",
            base64_data_uri=data_uri,
            bucket_name=self.bucket_name
        )

        # [FIX ĐÂY RỒI]: Trả về đúng đối tượng types.Part chứa cái URI vừa upload
        return types.Part.from_uri(
            file_uri=public_url,
            mime_type=artifact.inline_data.mime_type
        )


artifact_service = SupabaseArtifactService()