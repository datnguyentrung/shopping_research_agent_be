from typing import Union

from app.schemas.product_schemas import CapturedData
from app.schemas.ui_chunks import A2UIChunk

def build_interactive_product_chunk(product_data: Union[dict, CapturedData]) -> A2UIChunk:
    """Normalize product shape and emit card payload for swipe UI."""
    if isinstance(product_data, dict):
        product_model = CapturedData(**product_data)
    else:
        product_model = product_data

    return A2UIChunk(
        a2ui={
            "type": "a2ui_interactive_product",
            "data": {
                "product": product_model.model_dump(by_alias=True, exclude_none=True),
                "reasonsToReject": [
                    "Giá quá cao",
                    "Không hợp phong cách",
                    "Thương hiệu",
                    "Tính năng",
                    "Khác",
                ],
                "allowTextInput": True,
                "textInputPlaceholder": "Mô tả chi tiết hơn điều bạn không thích hoặc muốn thay đổi...",
            },
        }
    )