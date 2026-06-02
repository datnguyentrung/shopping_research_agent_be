from uuid import UUID

from pydantic import ConfigDict
from pydantic.alias_generators import to_camel

from app.entities.virtual_try_on import VirtualTryOnStatus
from app.schema.conversation_schemas import Time


class VirtualTryOnSchema(Time):
    model_config = ConfigDict(populate_by_name=True, alias_generator=to_camel, from_attributes=True)

    id: UUID
    product_path: str
    product_name: str | None
    product_image_url: str | None
    product_price: float | None
    status: VirtualTryOnStatus
    image_url: str | None
    error: str | None
    description: str | None
