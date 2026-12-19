from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pymongo
from beanie import Document, Indexed
from pydantic import BaseModel, EmailStr, Field, field_validator


DEFAULT_NOTIFICATION_PREFS: Dict[str, Any] = {
    "remind_watering": True,
    "remind_seasonal": True,
    "remind_recovery": True,
}


def normalize_notification_prefs(raw: Any) -> Dict[str, Any]:
    """Normalize notification preferences into a dict supporting Flutter and legacy keys."""
    prefs: Dict[str, Any] = dict(DEFAULT_NOTIFICATION_PREFS)
    if raw is None:
        return prefs

    if isinstance(raw, BaseModel):
        source = raw.model_dump()
    elif isinstance(raw, dict):
        source = raw
    else:
        return prefs

    # Translate legacy schema keys when canonical Flutter keys are not explicitly set
    if "mute_routine_watering" in source and "remind_watering" not in source:
        prefs["remind_watering"] = not bool(source["mute_routine_watering"])
    if "relocation_alerts" in source and "remind_seasonal" not in source:
        prefs["remind_seasonal"] = bool(source["relocation_alerts"])
    if "recovery_mode_alerts" in source and "remind_recovery" not in source:
        prefs["remind_recovery"] = bool(source["recovery_mode_alerts"])
    if "nutrition_reminders" in source and "remind_nutrition" not in source:
        prefs["remind_nutrition"] = bool(source["nutrition_reminders"])
    if "health_checkup_prompts" in source and "remind_checkup" not in source:
        prefs["remind_checkup"] = bool(source["health_checkup_prompts"])

    # Preserve canonical and any additional client preference keys
    legacy_only_keys = {
        "mute_routine_watering",
        "nutrition_reminders",
        "health_checkup_prompts",
        "recovery_mode_alerts",
        "relocation_alerts",
    }
    for key, value in source.items():
        if key not in legacy_only_keys:
            prefs[key] = value

    return prefs


class NotificationPrefs(BaseModel):
    """Legacy preference model retained for backward compatibility."""

    mute_routine_watering: bool = False
    nutrition_reminders: bool = True
    health_checkup_prompts: bool = True
    recovery_mode_alerts: bool = True
    relocation_alerts: bool = True

#
# class User(Document):
#     full_name: str
#     email: Indexed(EmailStr, unique=True)
#     hashed_password: str
#     fcm_token: Optional[str] = None
#     notification_prefs: Dict[str, Any] = Field(
#         default_factory=lambda: dict(DEFAULT_NOTIFICATION_PREFS)
#     )
#
#     # Environmental & Safety Context
#     gps_lat: Optional[float] = None
#     gps_lon: Optional[float] = None
#     city_name: Optional[str] = None
#     has_pets: bool = False
#     has_children: bool = False
#     created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
#
#     @field_validator("notification_prefs", mode="before")
#     @classmethod
#     def _coerce_notification_prefs(cls, value: Any) -> Dict[str, Any]:
#         return normalize_notification_prefs(value)
#
#     class Settings:
#         name = "users"  # MongoDB Collection name

class User(Document):
    full_name: str
    email: Indexed(EmailStr, unique=True)
    hashed_password: str
    fcm_token: Optional[str] = None
    notification_prefs: Dict[str, Any] = Field(
        default_factory=lambda: dict(DEFAULT_NOTIFICATION_PREFS)
    )

    # Environmental & Safety Context
    # gps_lat: Optional[float] = None
    # gps_lon: Optional[float] = None
    gps_enc: Optional[str] = None
    city_name: Optional[str] = None
    has_pets: bool = False
    has_children: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # --- Access control ---
    role: str = "user"  # "user" | "admin"

    # --- Multi-factor authentication (TOTP) ---
    mfa_enabled: bool = False
    mfa_secret_enc: Optional[str] = None  # Fernet-encrypted base32 secret
    mfa_backup_code_hashes: List[str] = Field(default_factory=list)
    mfa_last_used_step: Optional[int] = None  # TOTP replay protection

    # --- Brute-force protection ---
    failed_login_count: int = 0
    locked_until: Optional[datetime] = None

    @field_validator("notification_prefs", mode="before")
    @classmethod
    def _coerce_notification_prefs(cls, value: Any) -> Dict[str, Any]:
        return normalize_notification_prefs(value)

    class Settings:
        name = "users"  # MongoDB Collection name


class SpeciesCatalog(Document):
    species_id: str
    common_name: str
    scientific_name: str
    sensitivity_level: str  # "Hardy" or "Sensitive"
    is_toxic_to_pets: bool
    ideal_sunlight_hours: str
    light_type: str
    base_water_days: int
    base_nutrition_days: int
    recommended_fertilizer: str

    # Child-safety flag. None means "same as is_toxic_to_pets" (legacy behaviour:
    # the app has always described toxicity as "pets and children").
    is_toxic_to_children: Optional[bool] = None

    # Tamper-evidence for the safety flags (SHA-256 digest + ECDSA P-256 signature)
    safety_sha256: Optional[str] = None
    safety_signature: Optional[str] = None
    safety_key_id: Optional[str] = None

    class Settings:
        name = "species_catalog"
        indexes = [
            pymongo.IndexModel([("species_id", pymongo.ASCENDING)], unique=True)
        ]


class UserPlant(Document):
    user_id: str
    species_id: str
    common_name: str
    scientific_name: str
    nickname: str
    height_cm: float
    pot_size_inches: float
    image_url: str
    sensitivity_level: str
    is_toxic_to_pets: bool
    ideal_sunlight_hours: str
    recommended_fertilizer: str
    health_status: str = "Thriving"
    placement: Dict[str, Any] = Field(default_factory=dict)
    current_room: Optional[str] = None
    water_interval_days: int = 7
    nutrition_interval_days: int = 30
    next_water_date: datetime
    next_nutrition_date: datetime
    next_checkup_date: datetime
    pending_relocation: Optional[Dict[str, Any]] = None
    history_logs: List[Dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    is_toxic_to_children: Optional[bool] = None
    safety_sha256: Optional[str] = None
    safety_signature: Optional[str] = None
    safety_key_id: Optional[str] = None

    class Settings:
        name = "user_plants"
        indexes = [
            pymongo.IndexModel([("user_id", pymongo.ASCENDING)]),
        ]


class AuditLog(Document):
    """Append-only, hash-chained, ECDSA-signed audit trail.

    entry_hash = SHA256(prev_hash || canonical_json(entry fields))
    Altering, deleting or re-ordering any row breaks every later hash.
    """

    seq: int
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    actor_id: Optional[str] = None
    actor_role: Optional[str] = None
    action: str
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    outcome: str = "success"  # success | denied | failure
    ip: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    entry_hash: str
    signature: Optional[str] = None
    key_id: Optional[str] = None

    class Settings:
        name = "audit_logs"
        indexes = [
            pymongo.IndexModel([("seq", pymongo.ASCENDING)], unique=True),
            pymongo.IndexModel([("actor_id", pymongo.ASCENDING)]),
        ]


# --- Request / Response Pydantic Schemas for the Router ---
class CandidatePlant(BaseModel):
    species_id: str
    common_name: str
    scientific_name: str
    confidence: float
    light: str = "3-4 hrs bright indirect light"
    water: str = "Every 7 days"
    humidity: str = "Moderate (40-50%)"
    is_toxic_to_pets: bool = False
    toxic_note: str = ""
    required_user_inputs: List[str] = Field(
        default_factory=lambda: ["height_cm", "pot_size_inches"]
    )


class IdentificationResponse(BaseModel):
    status: str
    temp_image_path: str
    candidates: List[CandidatePlant]


class ConfirmPlantRequest(BaseModel):
    selected_species_id: str = Field(..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_\-]+$")
    nickname: Optional[str] = Field(default=None, max_length=60)
    height_cm: float = Field(..., gt=0.0, le=1000.0)
    pot_size_inches: float = Field(..., gt=0.0, le=100.0)
    current_room: str = Field(..., min_length=1, max_length=60)
    temp_image_path: str = Field(..., min_length=1, max_length=300)
    # gps_lat: Optional[float] = None
    # gps_lon: Optional[float] = None
    gps_enc: Optional[str] = None
    # Optional solar geometry (validated ranges)
    window_azimuth_deg: Optional[float] = Field(default=None, ge=0.0, lt=360.0)
    sun_elevation_deg: Optional[float] = Field(default=None, ge=0.0, le=90.0)

    @field_validator("current_room")
    @classmethod
    def _validate_room(cls, v: str) -> str:
        v = v.strip()
        if not v or any(ord(c) < 32 for c in v):
            raise ValueError("invalid room name")
        return v

    @field_validator("nickname")
    @classmethod
    def _validate_nickname(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if any(ord(c) < 32 for c in v):
            raise ValueError("invalid nickname")
        return v or None


class HistoryLogEntry(BaseModel):
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    event_type: str  # e.g., "PLANT_ADDED", "HEALTH_CHECKUP", "WATERED"
    image_url: Optional[str] = None
    condition: Optional[str] = None
    confidence: Optional[float] = None
    canopy_greenness_pct: Optional[float] = None
    health_status_assigned: Optional[str] = None
    treatment_recommended: Optional[str] = None
    notes: Optional[str] = None

class GPSInput(BaseModel):
    gps_lat: Optional[float] = Field(None, ge=-90.0, le=90.0)
    gps_lon: Optional[float] = Field(None, ge=-180.0, le=180.0)