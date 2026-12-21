import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.schemas.models import User
from app.security import ROLE_ADMIN, get_current_user
from app.services.notifier import run_weather_relocation_check

router = APIRouter(prefix="/notifications", tags=["Notifications"])


class WeatherRelocationTestRequest(BaseModel):
    all_users: bool = False
    temp_c: Optional[float] = Field(default=None, ge=-80.0, le=70.0)
    clouds_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    daylight_hours: Optional[float] = Field(default=None, ge=0.0, le=24.0)
    city: Optional[str] = Field(default=None, max_length=100)


@router.post("/test-weather-relocation")
async def trigger_weather_relocation_test(
    payload: Optional[WeatherRelocationTestRequest] = Body(default=None),
    current_user: User = Depends(get_current_user),
):
    """Trigger the weather + placement relocation check immediately for QA testing."""
    weather_override: Optional[Dict[str, Any]] = None
    target_user_id: Optional[str] = str(current_user.id)

    if payload is not None:
        has_weather_override = any(
            value is not None
            for value in (
                payload.temp_c,
                payload.clouds_pct,
                payload.daylight_hours,
                payload.city,
            )
        )

        if payload.all_users:
            if has_weather_override:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Mock weather overrides can only run against your own account.",
                )
            if getattr(current_user, "role", "user") != ROLE_ADMIN:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Global test sweeps require the admin role.",
                )
            if os.getenv("ALLOW_GLOBAL_WEATHER_TEST", "").lower() != "true":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Global test sweeps require ALLOW_GLOBAL_WEATHER_TEST=true.",
                )
            target_user_id = None

        if has_weather_override:
            weather_override = {
                "temp_c": payload.temp_c if payload.temp_c is not None else 20.0,
                "clouds_pct": payload.clouds_pct if payload.clouds_pct is not None else 50.0,
                "daylight_hours": (
                    payload.daylight_hours if payload.daylight_hours is not None else 12.0
                ),
                "city": payload.city or current_user.city_name or "Test location",
            }

    summary = await run_weather_relocation_check(
        target_user_id=target_user_id,
        weather_override=weather_override,
    )
    return {"status": "completed", **summary}