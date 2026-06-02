from enum import Enum
from typing import List
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.schema.product_schemas import CapturedData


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