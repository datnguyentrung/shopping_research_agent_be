import os
import cv2
import numpy as np
import torch
from torchvision.ops import box_convert
from PIL import Image

# Import Grounding DINO (Tìm vật thể bằng chữ)
from grounding_dino.groundingdino.util.inference import load_model, load_image, predict
# Import SAM 2 (Cắt viền tạo mask)
from sam2.build_sam import build_sam2
from sam2.sam2_image_predictor import SAM2ImagePredictor

# ==========================================
# 1. CẤU HÌNH ĐƯỜNG DẪN & PROMPT
# ==========================================
IMAGE_PATH = "test_image.jpg"
TEXT_PROMPT = "shirt."  # Bắt buộc phải có dấu chấm ở cuối câu cho DINO

# Sử dụng bản SAM 2 Small và DINO Tiny để chạy mượt trên 6GB VRAM
SAM2_CHECKPOINT = "./checkpoints/sam2.1_hiera_small.pt"
SAM2_CONFIG = "configs/sam2.1/sam2.1_hiera_s.yaml"
DINO_CHECKPOINT = "./gdino_checkpoints/groundingdino_swint_ogc.pth"
DINO_CONFIG = "./grounding_dino/groundingdino/config/GroundingDINO_SwinT_OGC.py"

device = "cuda" if torch.cuda.is_available() else "cpu"

# ==========================================
# 2. KHỞI TẠO MÔ HÌNH (Lên VRAM GPU)
# ==========================================
print("1. Đang tải Grounding DINO lên GPU...")
grounding_model = load_model(DINO_CONFIG, DINO_CHECKPOINT, device=device)

print("2. Đang tải SAM 2 lên GPU...")
# Tối ưu hóa bộ nhớ cho RTX 3060 (Ép chạy nửa bán chính xác)
torch.autocast(device_type="cuda", dtype=torch.bfloat16).__enter__()
sam2_model = build_sam2(SAM2_CONFIG, SAM2_CHECKPOINT, device=device)
sam2_predictor = SAM2ImagePredictor(sam2_model)

# ==========================================
# 3. THỰC THI (Luồng xử lý chính)
# ==========================================
print("3. Đang đọc ảnh và tìm cái áo...")
image_source, image = load_image(IMAGE_PATH)

# Bước A: DINO tìm khung chữ nhật (Bounding Box) bao quanh cái áo
boxes, confidences, labels = predict(
    model=grounding_model,
    image=image,
    caption=TEXT_PROMPT,
    box_threshold=0.3,  # Độ nhạy tìm kiếm
    text_threshold=0.25,
)

if len(boxes) == 0:
    print("❌ DINO không tìm thấy cái áo nào trong ảnh!")
else:
    print(f"✅ Đã tìm thấy {len(boxes)} cái áo! Bắt đầu cắt viền tạo Mask...")

    # Chuyển đổi hệ tọa độ của Box từ DINO sang chuẩn của SAM 2
    h, w, _ = image_source.shape
    boxes = boxes * torch.Tensor([w, h, w, h])
    xyxy = box_convert(boxes=boxes, in_fmt="cxcywh", out_fmt="xyxy").numpy()

    # Bước B: SAM 2 nhận Box và xuất ra Alpha Mask chi tiết
    sam2_predictor.set_image(image_source)
    masks, scores, _ = sam2_predictor.predict(
        point_coords=None,
        point_labels=None,
        box=xyxy,
        multimask_output=False,
    )

    # Gộp các mảnh mask lại thành 1 ảnh nền đen, áo trắng
    final_mask = np.zeros((h, w), dtype=np.uint8)
    for mask in masks:
        final_mask[mask[0] > 0.0] = 255  # 255 là mã màu Trắng tuyệt đối

    # Lưu kết quả
    cv2.imwrite("alpha_mask_result.png", final_mask)
    print("🎉 THÀNH CÔNG! Đã lưu mặt nạ bóc tách vào file 'alpha_mask_result.png'.")