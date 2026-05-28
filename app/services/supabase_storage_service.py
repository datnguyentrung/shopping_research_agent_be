import base64
import uuid
import logging
from supabase import create_client, Client
from app.core.config import settings

logger = logging.getLogger(__name__)

# Khởi tạo client Supabase
supabase: Client = create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_KEY)


async def upload_base64_to_supabase(folder_path: str, base64_data_uri: str, bucket_name: str = "vto_results") -> str:
    """
    Nhận chuỗi Data URI (base64) từ AI, upload lên Supabase theo thư mục và trả về Public URL.
    """
    try:
        # 1. Tách phần header (data:image/jpeg;base64,) và phần data thực sự
        if "," in base64_data_uri:
            header, encoded = base64_data_uri.split(",", 1)
            file_ext = header.split(";")[0].split("/")[1]
            if file_ext == "jpeg": file_ext = "jpg"
        else:
            encoded = base64_data_uri
            file_ext = "jpg"  # Fallback

        # 2. Decode base64 thành bytes
        image_bytes = base64.b64decode(encoded)

        # 3. Tạo tên file và đường dẫn đầy đủ
        file_name = f"vto_{uuid.uuid4().hex}.{file_ext}"

        # Xử lý folder_path an toàn (xóa dấu / thừa ở hai đầu nếu có)
        safe_folder = folder_path.strip('/')
        full_path = f"{safe_folder}/{file_name}" if safe_folder else file_name

        # 4. Upload lên Supabase Storage
        logger.info(f"Đang upload file lên đường dẫn: {full_path} (Bucket: {bucket_name})...")
        res = supabase.storage.from_(bucket_name).upload(
            path=full_path,
            file=image_bytes,
            file_options={"content-type": f"image/{file_ext}"}
        )

        # Tận dụng res để log metadata (rất hữu ích khi debug)
        # res thường là một JSON/Dict trả về thông tin file trên Supabase
        logger.debug(f"Upload response metadata: {res}")

        # 5. Lấy Public URL (Lưu ý: Phải truyền full_path vào đây)
        public_url = supabase.storage.from_(bucket_name).get_public_url(full_path)
        logger.info(f"✅ Upload thành công: {public_url}")

        return public_url

    except Exception as e:
        logger.error(f"❌ Lỗi khi upload ảnh lên Supabase: {str(e)}")
        raise e