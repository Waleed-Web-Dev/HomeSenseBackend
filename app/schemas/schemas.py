import re
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.schemas.models import DEFAULT_NOTIFICATION_PREFS, normalize_notification_prefs
from app.services.privacy import truncate_coord


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _clean_text(value: Optional[str], max_len: int) -> Optional[str]:
    """Strip, reject control characters, enforce a max length."""
    if value is None:
        return None
    value = value.strip()
    if _CONTROL_CHARS.search(value):
        raise ValueError("control characters are not allowed")
    if len(value) > max_len:
        raise ValueError(f"must be at most {max_len} characters")
    return value


class UserCreate(BaseModel):
    full_name: str = Field(..., min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    gps_lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    gps_lon: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    city_name: Optional[str] = Field(default=None, max_length=100)
    has_pets: bool = False
    has_children: bool = False

    @field_validator("gps_lat", "gps_lon", mode="after")
    @classmethod
    def _truncate_gps(cls, value: Optional[float]) -> Optional[float]:
        # Privacy: accept/store only ~1 km precision, whatever the client sent.
        return truncate_coord(value)

    @field_validator("full_name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        v = _clean_text(v, 100)
        if not v:
            raise ValueError("full_name must not be blank")
        return v

    @field_validator("city_name")
    @classmethod
    def _validate_city(cls, v: Optional[str]) -> Optional[str]:
        return _clean_text(v, 100)

    @field_validator("password")
    @classmethod
    def _validate_password(cls, v: str) -> str:
        if not re.search(r"[A-Za-z]", v) or not re.search(r"\d", v):
            raise ValueError("password must contain at least one letter and one digit")
        return v


class UserOnboardingUpdate(BaseModel):
    gps_lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    gps_lon: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    city_name: Optional[str] = Field(default=None, max_length=100)
    has_pets: Optional[bool] = None
    has_children: Optional[bool] = None
    notification_prefs: Optional[Dict[str, Any]] = None

    @field_validator("gps_lat", "gps_lon", mode="after")
    @classmethod
    def _truncate_gps(cls, value: Optional[float]) -> Optional[float]:
        # Privacy: accept/store only ~1 km precision, whatever the client sent.
        return truncate_coord(value)

    @field_validator("city_name")
    @classmethod
    def _validate_city(cls, v: Optional[str]) -> Optional[str]:
        return _clean_text(v, 100)

    @field_validator("notification_prefs")
    @classmethod
    def _validate_prefs(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if v is None:
            return v
        if len(v) > 30:
            raise ValueError("too many notification preference keys")
        for key, val in v.items():
            if not re.fullmatch(r"[a-z_]{1,40}", str(key)):
                raise ValueError("invalid notification preference key")
            if not isinstance(val, bool):
                raise ValueError("notification preference values must be booleans")
        return v


class FCMTokenRequest(BaseModel):
    fcm_token: Optional[str] = Field(default=None, max_length=4096)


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
    role: str = "user"
    mfa_enabled: bool = False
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


class MfaChallengeResponse(BaseModel):
    """Returned by /auth/login when the account has MFA enabled."""

    mfa_required: bool = True
    mfa_token: str
    token_type: str = "mfa_challenge"


class MfaVerifyLoginRequest(BaseModel):
    mfa_token: str = Field(..., max_length=2048)
    code: str = Field(..., min_length=6, max_length=20)  # 6-digit TOTP or backup code


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaCodeRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=20)


class MfaEnableResponse(BaseModel):
    mfa_enabled: bool
    backup_codes: List[str]


class MfaDisableRequest(BaseModel):
    password: str = Field(..., max_length=128)
    code: str = Field(..., min_length=6, max_length=20)


# ---------------------------------------------------------------------------
# Plant placement / solar validation
# ---------------------------------------------------------------------------
_ROOM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _\-'.&/(),]{0,59}$")


def validate_room_name(value: str) -> str:
    value = (value or "").strip()
    if not _ROOM_RE.fullmatch(value):
        raise ValueError(
            "room name must be 1-60 characters (letters, digits, spaces and - _ ' . & / ( ))"
        )
    return value


class PlacementUpdate(BaseModel):
    """Validated window/solar geometry for a plant's position."""

    model_config = ConfigDict(extra="forbid")

    room_name: str
    # Compass bearing the window faces: 0 = N, 90 = E, 180 = S, 270 = W
    window_azimuth_deg: Optional[float] = Field(default=None, ge=0.0, lt=360.0)
    # Sun elevation above horizon at the plant's position (0 = horizon, 90 = zenith)
    sun_elevation_deg: Optional[float] = Field(default=None, ge=0.0, le=90.0)
    # Tilt of the surface the plant sits on / window (0 = horizontal, 90 = vertical)
    window_tilt_deg: Optional[float] = Field(default=None, ge=0.0, le=90.0)
    distance_from_window_m: Optional[float] = Field(default=None, ge=0.0, le=20.0)

    @field_validator("room_name")
    @classmethod
    def _room(cls, v: str) -> str:
        return validate_room_name(v)

