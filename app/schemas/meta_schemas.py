"""``GET /api/v1/meta``: the API version and the features this server can offer right now."""

from pydantic import BaseModel, Field


class ApiMetaResponse(BaseModel):
    version: str
    phone_change_enabled: bool = Field(
        ...,
        description=(
            "False while one-time codes go by email only: a new phone number is proven by a "
            "text message, so the apps hide Change phone number"
        ),
    )
