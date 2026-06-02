import os
from PIL import Image, UnidentifiedImageError
import logging

logger = logging.getLogger(__name__)


def sanitize_and_standardize_image(file_path: str) -> str:
    """
    Mở file ảnh, kiểm tra tính hợp lệ và ép chuyển đổi về chuẩn JPEG.
    Ghi đè file cũ để tiết kiệm dung lượng.
    """
    try:
        # Cố gắng mở file để xem nó có thực sự là ảnh không
        with Image.open(file_path) as img:
            # Nếu ảnh có kênh Alpha (trong suốt như PNG/WebP), ép về RGB (nền trắng)
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            elif img.mode != "RGB":
                img = img.convert("RGB")

            # Lưu lại đè lên chính file cũ với định dạng JPEG chuẩn
            img.save(file_path, format="JPEG", quality=95)

        return file_path

    except UnidentifiedImageError:
        # Nếu vào đây tức là file tải về là HTML, PDF hoặc rác
        os.remove(file_path)
        logger.error(f"[Sanitize] File không phải là ảnh hợp lệ: {file_path}")
        raise ValueError("File tải về bị hỏng hoặc không phải là định dạng ảnh.")

    except Exception as e:
        if os.path.exists(file_path):
            os.remove(file_path)
        logger.error(f"[Sanitize] Lỗi xử lý ảnh: {str(e)}")
        raise ValueError(f"Không thể xử lý ảnh đầu vào: {str(e)}")