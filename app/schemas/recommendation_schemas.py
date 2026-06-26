from enum import Enum
from typing import List
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.schemas.product_schemas import CapturedData


class ProductCategory(str, Enum):
    UPPER_BODY = "Upper-body"
    LOWER_BODY = "Lower-body"
    DRESS = "Full-body"
    OTHER = "Other"


class PersonalizedRecommendationResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, alias_generator=to_camel)

    product_category: ProductCategory
    products: List[CapturedData]


# Tên class mới được áp dụng
class PersonalizedRecommendationResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, alias_generator=to_camel)

    # Dùng snake_case trong Python, alias_generator sẽ tự chuyển thành camelCase khi dump JSON
    personalized_recommendation_responses: List[PersonalizedRecommendationResponse]
    reason_recommend: str | None = None


# ==========================================
# 1. CẤU TRÚC CHO BẢNG ĐỐI CHIẾU NHANH
# ==========================================
class ComparisonData(BaseModel):
    criteria_1_name: str = Field(description="Tên tiêu chí 1 (VD: Thời lượng pin / Camera)")
    criteria_1_value: str = Field(description="Đánh giá ngắn gọn cho tiêu chí 1")
    criteria_2_name: str = Field(description="Tên tiêu chí 2")
    criteria_2_value: str = Field(description="Đánh giá ngắn gọn cho tiêu chí 2")
    criteria_3_name: str = Field(description="Tên tiêu chí 3")
    criteria_3_value: str = Field(description="Đánh giá ngắn gọn cho tiêu chí 3")
    pros: str = Field(description="Ưu điểm nổi bật nhất (cực ngắn)")
    target_persona: str = Field(description="Chân dung người dùng (VD: Sinh viên, Dân văn phòng, Quản lý)")


# ==========================================
# 2. CẤU TRÚC CHO TỪNG SẢN PHẨM (4 Sản phẩm)
# ==========================================
class ProductRecommendation(BaseModel):
    product_id: str = Field(description="Mã ID gốc của sản phẩm để map dữ liệu")
    product_name: str = Field(description="Tên sản phẩm đầy đủ")
    image_url: str = Field(description="URL file ảnh của sản phẩm")
    product_url: str = Field(description="URL trang mua hàng trên sàn TMĐT")

    # Khoản đầu tư & Neo giá (Quy tắc 3)
    price_formatted: str = Field(description="Giá tiền định dạng chuẩn (VD: 3.500.000 VND)")
    price_framing: str = Field(
        description="Câu văn neo giá/đóng khung giá trị (VD: Mức giá 3.5 triệu - bằng chưa tới một nửa bản Pro...)")

    # Trải nghiệm thực tế (Quy tắc 1 & 5)
    pas_benefit_1: str = Field(description="Lợi ích 1 viết theo cấu trúc PAS (Problem - Agitate - Solution)")
    pas_benefit_2: str = Field(description="Lợi ích 2 mô tả trải nghiệm thực tế sống động")
    social_proof: str = Field(description="Dữ liệu kiểm chứng / Bằng chứng xã hội")

    # Điểm đánh đổi (Quy tắc 2)
    drawback_and_fix: str = Field(description="Điểm đánh đổi chân thật và cách hợp lý hóa (Pratfall Effect)")

    # Biến cờ quyết định (Quy tắc 4)
    is_top_choice: bool = Field(description="Gắn True nếu đây là sản phẩm được Khuyên dùng (Bản Quốc dân hoặc Đa năng)")

    # Dữ liệu cho bảng so sánh cuối
    comparison: ComparisonData = Field(description="Dữ liệu đưa vào bảng đối chiếu nhanh")


# ==========================================
# 3. CẤU TRÚC CHO PHẦN CHỐT SALE NHANH
# ==========================================
class QuickDecision(BaseModel):
    title: str = Field(description="Tiêu đề quyết định (VD: Bình yên chi tiêu / Bước đệm an toàn)")
    description: str = Field(description="Viễn cảnh thuyết phục nếu chọn dòng này")
    action_text: str = Field(description="Dòng chữ cho nút mua (VD: 👉 Chọn dòng tiết kiệm)")
    product_url: str = Field(description="URL trang mua hàng tương ứng để gắn vào nút")


# ==========================================
# 4. OBJECT TỔNG TRẢ VỀ CHO FRONTEND
# ==========================================
class FinalSummaryResponse(BaseModel):
    expert_insight: str = Field(description="2-3 câu bắt mạch nhu cầu, lồng ghép social proof hoặc FOMO ngầm")
    products: List[ProductRecommendation] = Field(description="Danh sách đúng 4 sản phẩm theo hiệu ứng Decoy")
    quick_decisions: List[QuickDecision] = Field(description="Danh sách 4 viễn cảnh quyết định nhanh")
    pro_tip: str = Field(description="1 bí kíp dùng tối ưu của dân Pro (không phải HDSD)")