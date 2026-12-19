import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
from urllib.request import urlopen

import firebase_admin
from beanie import PydanticObjectId
from firebase_admin import credentials, messaging

from app.schemas.models import User, UserPlant, normalize_notification_prefs
from app.services.privacy import truncate_coord

try:
    import httpx
except ImportError:  # pragma: no cover - stdlib fallback when httpx is absent
    httpx = None

logger = logging.getLogger(__name__)

OWM_WEATHER_URL = "https://api.openweathermap.org/data/2.5/weather"
FIREBASE_CREDENTIALS_PATH = os.getenv(
    "FIREBASE_CREDENTIALS_PATH", "app/aiFirebaseCredential.json"
)


def _init_firebase_if_available() -> bool:
    if firebase_admin._apps:
        return True
    if not os.path.exists(FIREBASE_CREDENTIALS_PATH):
        logger.warning(
            "Firebase credentials file not found at %s; FCM push delivery is disabled.",
            FIREBASE_CREDENTIALS_PATH,
        )
        return False
    try:
        cred = credentials.Certificate(FIREBASE_CREDENTIALS_PATH)
        firebase_admin.initialize_app(cred)
        return True
    except Exception as exc:
        logger.warning("Failed to initialize Firebase Admin SDK: %s", exc)
        return False


# Initialize once at import/startup when credentials are available
_init_firebase_if_available()


def _to_utc(dt: datetime) -> datetime:
    """Normalize naive or aware datetimes into UTC for safe comparisons."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_notification_enabled(
    user: User, action_type: str, is_recovery: bool = False
) -> bool:
    """Evaluate granular user notification_prefs before dispatching FCM pushes."""
    prefs = normalize_notification_prefs(user.notification_prefs)
    action = action_type.upper()

    if action == "WATER":
        return prefs.get("remind_watering", True) is not False

    if action == "NUTRITION":
        if "remind_nutrition" in prefs:
            return prefs["remind_nutrition"] is not False
        return prefs.get("remind_watering", True) is not False

    if action == "CHECKUP":
        if is_recovery:
            return prefs.get("remind_recovery", True) is not False
        if "remind_checkup" in prefs:
            return prefs["remind_checkup"] is not False
        return prefs.get("remind_recovery", True) is not False

    if action == "RELOCATE":
        return prefs.get("remind_seasonal", True) is not False

    return True


def send_plant_push(
    fcm_token: Optional[str],
    title: str,
    body: str,
    plant_id: str,
    action_type: str,
) -> bool:
    """Send an FCM push notification with plant_id and action_type data payload."""
    if not fcm_token or not fcm_token.strip():
        return False
    if not _init_firebase_if_available():
        return False

    message = messaging.Message(
        notification=messaging.Notification(title=title, body=body),
        data={
            "plant_id": str(plant_id),
            "action_type": action_type.upper(),  # WATER | NUTRITION | CHECKUP | RELOCATE
        },
        token=fcm_token.strip(),
    )
    try:
        messaging.send(message)
        return True
    except Exception as exc:
        logger.warning("FCM send failed for plant %s (%s): %s", plant_id, action_type, exc)
        return False


def _parse_openweather_payload(
    data: Dict[str, Any], fallback_city: Optional[str] = None
) -> Dict[str, Any]:
    main = data.get("main") or {}
    clouds = data.get("clouds") or {}
    sys_info = data.get("sys") or {}

    temp_c = float(main["temp"])
    clouds_pct = float(clouds.get("all", 0.0))
    city = (data.get("name") or "").strip() or (fallback_city or "").strip() or "Local area"

    sunrise = sys_info.get("sunrise")
    sunset = sys_info.get("sunset")
    if (
        isinstance(sunrise, (int, float))
        and isinstance(sunset, (int, float))
        and sunset > sunrise
    ):
        daylight_hours = round((sunset - sunrise) / 3600.0, 2)
    else:
        daylight_hours = 12.0

    return {
        "temp_c": temp_c,
        "clouds_pct": clouds_pct,
        "city": city,
        "daylight_hours": daylight_hours,
    }


def _fetch_openweather_urllib(lat: float, lon: float, api_key: str) -> Dict[str, Any]:
    query = urlencode(
        {"lat": lat, "lon": lon, "appid": api_key, "units": "metric"}
    )
    url = f"{OWM_WEATHER_URL}?{query}"
    with urlopen(url, timeout=10) as response:
        if response.status != 200:
            raise RuntimeError(f"OpenWeatherMap HTTP {response.status}")
        return json.loads(response.read().decode("utf-8"))


async def fetch_openweather_data(
    lat: float, lon: float, fallback_city: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Fetch current metric weather and solar daylight hours from OpenWeatherMap."""
    api_key = (os.getenv("OWM_API_KEY") or "").strip()
    if not api_key:
        logger.warning("OWM_API_KEY environment variable is not configured; skipping weather check.")
        return None

    # Privacy: third-party weather API only ever sees ~1 km precision.
    lat, lon = truncate_coord(lat), truncate_coord(lon)

    try:
        if httpx is not None:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(
                    OWM_WEATHER_URL,
                    params={
                        "lat": lat,
                        "lon": lon,
                        "appid": api_key,
                        "units": "metric",
                    },
                )
                response.raise_for_status()
                raw_data = response.json()
        else:
            raw_data = await asyncio.to_thread(
                _fetch_openweather_urllib, lat, lon, api_key
            )

        return _parse_openweather_payload(raw_data, fallback_city=fallback_city)
    except Exception as exc:
        # Never include the API key in logs
        logger.warning(
            "OpenWeatherMap lookup failed for coordinates (%.4f, %.4f): %s",
            lat,
            lon,
            type(exc).__name__,
        )
        return None


def evaluate_relocation_rule(
    room_name: str,
    temp_c: float,
    clouds_pct: float,
    daylight_hours: float,
) -> Optional[Dict[str, str]]:
    """Evaluate outdoor weather against a plant's indoor room placement."""
    room = (room_name or "").strip().lower()
    if not room:
        return None

    # 1. Cold Window Draft
    if temp_c <= 10.0 and "window" in room and "no window" not in room:
        target_room = "Bright room, no window"
        if target_room.lower() != room:
            return {
                "target_room": target_room,
                "severity": "severe",
                "reason": (
                    f"Cold window draft detected ({temp_c:.1f}°C outside). "
                    "Move away from chilly glass to protect foliage and roots."
                ),
            }

    # 2. Heat / Leaf Scorch
    if temp_c >= 29.0 and clouds_pct <= 30.0 and ("south" in room or "west" in room):
        target_room = "East window"
        if target_room.lower() != room:
            return {
                "target_room": target_room,
                "severity": "severe",
                "reason": (
                    f"Intense heat and direct sun ({temp_c:.1f}°C, {clouds_pct:.0f}% clouds). "
                    "Move to gentler morning light to prevent leaf scorch."
                ),
            }

    # 3. Low Light / Overcast
    if (daylight_hours < 10.5 or clouds_pct >= 75.0) and (
        "north" in room or "hallway" in room or "no window" in room
    ):
        target_room = "South window"
        if target_room.lower() != room:
            return {
                "target_room": target_room,
                "severity": "advisory",
                "reason": (
                    f"Low light conditions ({daylight_hours:.1f}h daylight, {clouds_pct:.0f}% clouds). "
                    "Move to a brighter window for stronger indirect light."
                ),
            }

    return None


async def run_weather_relocation_check(
    target_user_id: Optional[str] = None,
    weather_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate weather + placement rules across eligible users and dispatch relocation alerts."""
    now = datetime.now(timezone.utc)
    users: List[User] = []

    if target_user_id is not None:
        try:
            user = await User.get(PydanticObjectId(target_user_id))
        except Exception:
            user = None
        if user and (
            (user.gps_lat is not None and user.gps_lon is not None)
            or weather_override is not None
        ):
            users = [user]
    else:
        users = await User.find(
            {"gps_lat": {"$ne": None}, "gps_lon": {"$ne": None}}
        ).to_list()

    users_checked = 0
    plants_evaluated = 0
    alerts_triggered = 0
    triggered_details: List[Dict[str, Any]] = []

    for user in users:
        # Skip users who disabled seasonal alerts
        if not is_notification_enabled(user, "RELOCATE"):
            continue

        if weather_override is not None:
            weather = {
                "temp_c": float(weather_override.get("temp_c", 20.0)),
                "clouds_pct": float(weather_override.get("clouds_pct", 50.0)),
                "daylight_hours": float(weather_override.get("daylight_hours", 12.0)),
                "city": (
                    weather_override.get("city")
                    or user.city_name
                    or "Test location"
                ),
            }
        else:
            if user.gps_lat is None or user.gps_lon is None:
                continue
            weather = await fetch_openweather_data(
                user.gps_lat, user.gps_lon, fallback_city=user.city_name
            )
            if not weather:
                continue

        users_checked += 1
        city = weather["city"]
        temp_c = weather["temp_c"]
        clouds_pct = weather["clouds_pct"]
        daylight_hours = weather["daylight_hours"]

        plants = await UserPlant.find(UserPlant.user_id == str(user.id)).to_list()

        for plant in plants:
            # Skip plants that already have an active pending_relocation
            if plant.pending_relocation:
                continue

            plants_evaluated += 1
            placement = plant.placement if isinstance(plant.placement, dict) else {}
            current_room = (
                placement.get("room_name")
                or getattr(plant, "current_room", None)
                or ""
            )

            rule_match = evaluate_relocation_rule(
                room_name=current_room,
                temp_c=temp_c,
                clouds_pct=clouds_pct,
                daylight_hours=daylight_hours,
            )
            if not rule_match:
                continue

            target_room = rule_match["target_room"]
            severity = rule_match["severity"]
            reason_text = f"{city}: {rule_match['reason']}"

            plant.pending_relocation = {
                "target_room": target_room,
                "reason": reason_text,
                "severity": severity,
                "created_at": now.isoformat(),
            }
            await plant.save()

            plant_id_str = str(plant.id)
            plant_name = plant.nickname or plant.common_name
            push_sent = False

            if user.fcm_token and is_notification_enabled(user, "RELOCATE"):
                prefix = "⚠️ Urgent Relocation" if severity == "severe" else "🌤️ Light Advisory"
                push_sent = send_plant_push(
                    user.fcm_token,
                    title=f"{prefix}: Move {plant_name}",
                    body=f"Move to {target_room}. {reason_text}",
                    plant_id=plant_id_str,
                    action_type="RELOCATE",
                )

            alerts_triggered += 1
            triggered_details.append(
                {
                    "plant_id": plant_id_str,
                    "plant_name": plant_name,
                    "from_room": current_room,
                    "target_room": target_room,
                    "severity": severity,
                    "reason": reason_text,
                    "push_sent": push_sent,
                }
            )

    return {
        "checked_at": now.isoformat(),
        "users_checked": users_checked,
        "plants_evaluated": plants_evaluated,
        "alerts_triggered": alerts_triggered,
        "details": triggered_details,
    }


async def check_and_send_plant_reminders():
    """Hourly background job scanning due plant tasks across all users."""
    now = datetime.now(timezone.utc)
    due_plants = await UserPlant.find(
        {
            "$or": [
                {"next_water_date": {"$lte": now}},
                {"next_nutrition_date": {"$lte": now}},
                {"next_checkup_date": {"$lte": now}},
            ]
        }
    ).to_list()

    for plant in due_plants:
        try:
            user = await User.get(PydanticObjectId(plant.user_id))
        except Exception:
            continue

        if not user or not user.fcm_token:
            continue

        plant_id_str = str(plant.id)
        name = plant.nickname or plant.common_name
        room_name = (
            (plant.placement or {}).get("room_name")
            or getattr(plant, "current_room", None)
            or "your room"
        )
        updated = False

        # 1. Watering Notification
        if (
            plant.next_water_date is not None
            and _to_utc(plant.next_water_date) <= now
            and is_notification_enabled(user, "WATER")
        ):
            send_plant_push(
                user.fcm_token,
                title=f"💧 Water {name}",
                body=f"Your {plant.common_name} in {room_name} is ready for watering.",
                plant_id=plant_id_str,
                action_type="WATER",
            )
            plant.next_water_date = now + timedelta(hours=24)
            updated = True

        # 2. Nutrition / Fertilizer Notification
        if (
            plant.next_nutrition_date is not None
            and _to_utc(plant.next_nutrition_date) <= now
            and is_notification_enabled(user, "NUTRITION")
        ):
            send_plant_push(
                user.fcm_token,
                title=f"🌱 Feed {name}",
                body=f"Time for nutrition: Apply {plant.recommended_fertilizer}.",
                plant_id=plant_id_str,
                action_type="NUTRITION",
            )
            plant.next_nutrition_date = now + timedelta(hours=24)
            updated = True

        # 3. Smart Health Checkup / FSM Recovery Prompt
        if (
            plant.next_checkup_date is not None
            and _to_utc(plant.next_checkup_date) <= now
        ):
            is_recovery = plant.health_status == "Recovering"
            if is_notification_enabled(user, "CHECKUP", is_recovery=is_recovery):
                title = (
                    f"🚨 Recovery Checkup: {name}"
                    if is_recovery
                    else f"📸 Health Checkup: {name}"
                )
                body = (
                    f"{name} is in Recovery Mode. Snap a quick leaf photo so AI can track healing."
                    if is_recovery
                    else f"Time for {name}'s periodic checkup ({plant.sensitivity_level} schedule)."
                )
                send_plant_push(
                    user.fcm_token,
                    title=title,
                    body=body,
                    plant_id=plant_id_str,
                    action_type="CHECKUP",
                )
                plant.next_checkup_date = now + timedelta(hours=24)
                updated = True

        if updated:
            await plant.save()