from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.schemas.models import DEFAULT_NOTIFICATION_PREFS, normalize_notification_prefs


class UserCreate(BaseModel):
    full_name: str = Field(..., min_length=1, strip_whitespace=True)
    email: EmailStr
    password: str
    gps_lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    gps_lon: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    city_name: Optional[str] = None
    has_pets: bool = False
    has_children: bool = False


class UserOnboardingUpdate(BaseModel):
    gps_lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    gps_lon: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    city_name: Optional[str] = None
    has_pets: Optional[bool] = None
    has_children: Optional[bool] = None
    notification_prefs: Optional[Dict[str, Any]] = None


class FCMTokenRequest(BaseModel):
    fcm_token: Optional[str] = None


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    full_name: str
    email: EmailStr
    gps_lat: Optional[float] = None
    gps_lon: Optional[float] = None
    city_name: Optional[str] = None
    has_pets: bool = False
    has_children: bool = False
    notification_prefs: Dict[str, Any] = Field(
        default_factory=lambda: dict(DEFAULT_NOTIFICATION_PREFS)
    )

    @field_validator("id", mode="before")
    @classmethod
    def _serialize_object_id(cls, value: Any) -> str:
        return str(value)

    @field_validator("notification_prefs", mode="before")
    @classmethod
    def _coerce_notification_prefs(cls, value: Any) -> Dict[str, Any]:
        return normalize_notification_prefs(value)


class Token(BaseModel):
    access_token: str
    token_type: str
    user: UserResponse