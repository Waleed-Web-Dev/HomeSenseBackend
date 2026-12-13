import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.schemas.models import (
    CandidatePlant,
    ConfirmPlantRequest,
    IdentificationResponse,
    SpeciesCatalog,
    User,
    UserPlant,
)
from app.security import get_current_user
from app.services.disease_inference import disease_inference
from app.services.vision_inference import CONFIDENCE_THRESHOLD, run_species_inference

router = APIRouter(prefix="/plants", tags=["Plants"])
UPLOAD_DIR = "uploads/plants"
os.makedirs(UPLOAD_DIR, exist_ok=True)


ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "heic", "heif", "gif"}


def _safe_image_ext(filename: Optional[str]) -> str:
    if filename and "." in filename:
        raw_ext = filename.rsplit(".", 1)[-1].lower()
        clean_ext = re.sub(r"[^a-z0-9]", "", raw_ext)[:10]
        if clean_ext in ALLOWED_IMAGE_EXTENSIONS:
            return clean_ext
    return "jpg"


def serialize_plant(plant: UserPlant) -> Dict[str, Any]:
    """Serialize a UserPlant document with clean 24-char hex _id and plant_id."""
    data = plant.model_dump(mode="json", by_alias=True)
    plant_id_str = str(plant.id)
    data["_id"] = plant_id_str
    data["plant_id"] = plant_id_str
    data.pop("id", None)

    if not isinstance(data.get("placement"), dict):
        data["placement"] = {}
    if not data.get("current_room"):
        data["current_room"] = data["placement"].get("room_name")
    data.setdefault("pending_relocation", plant.pending_relocation)
    return data


@router.post("/upload-identify", response_model=IdentificationResponse)
async def upload_and_identify_plant(file: UploadFile = File(...)):
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image.")

    image_bytes = await file.read()
    ext = _safe_image_ext(file.filename)
    temp_path = os.path.join(UPLOAD_DIR, f"{uuid.uuid4()}.{ext}").replace("\\", "/")
    with open(temp_path, "wb") as f:
        f.write(image_bytes)

    # 1. Run ONNX inference in threadpool
    raw_predictions = await run_in_threadpool(run_species_inference, image_bytes)

    # 2. Query MongoDB via Beanie and enrich with biological & toxicity data
    candidates: List[CandidatePlant] = []
    for pred in raw_predictions:
        catalog_doc = await SpeciesCatalog.find_one(
            SpeciesCatalog.species_id == pred["species_id"]
        )

        if catalog_doc:
            humidity_str = (
                "High (50-70%)"
                if catalog_doc.sensitivity_level == "Sensitive"
                else "Moderate (40-50%)"
            )
            toxic_msg = (
                f"{catalog_doc.common_name} is toxic to pets and children if ingested."
                if catalog_doc.is_toxic_to_pets
                else ""
            )

            candidates.append(
                CandidatePlant(
                    species_id=catalog_doc.species_id,
                    common_name=catalog_doc.common_name,
                    scientific_name=catalog_doc.scientific_name,
                    confidence=round(float(pred["confidence"]), 4),
                    light=f"{catalog_doc.ideal_sunlight_hours} hrs {catalog_doc.light_type}",
                    water=f"Every {catalog_doc.base_water_days} days",
                    humidity=humidity_str,
                    is_toxic_to_pets=catalog_doc.is_toxic_to_pets,
                    toxic_note=toxic_msg,
                    required_user_inputs=["height_cm", "pot_size_inches"],
                )
            )
        else:
            fallback_name = pred.get(
                "common_name",
                pred["species_id"].replace("sp_", "").replace("_", " ").title(),
            )
            candidates.append(
                CandidatePlant(
                    species_id=pred["species_id"],
                    common_name=fallback_name,
                    scientific_name=pred.get("scientific_name", fallback_name),
                    confidence=round(float(pred["confidence"]), 4),
                    required_user_inputs=["height_cm", "pot_size_inches"],
                )
            )

    if not candidates:
        raise HTTPException(
            status_code=422, detail="Could not identify any plant from the image."
        )

    # 3. Check confidence threshold (0.75) for confirmed vs Top-3 ambiguous disambiguation
    if candidates[0].confidence >= CONFIDENCE_THRESHOLD:
        return IdentificationResponse(
            status="confirmed",
            temp_image_path=temp_path,
            candidates=[candidates[0]],
        )

    return IdentificationResponse(
        status="ambiguous",
        temp_image_path=temp_path,
        candidates=candidates,
    )


@router.post("/confirm-add", status_code=201)
async def confirm_and_add_plant(
    payload: ConfirmPlantRequest,
    current_user: User = Depends(get_current_user),
):
    species_info = await SpeciesCatalog.find_one(
        SpeciesCatalog.species_id == payload.selected_species_id
    )
    if not species_info:
        raise HTTPException(
            status_code=404, detail="Selected species not found in catalog."
        )

    now = datetime.now(timezone.utc)
    checkup_days = 7 if species_info.sensitivity_level == "Sensitive" else 30
    pot_factor = (
        0.85 if (payload.height_cm / max(payload.pot_size_inches, 1)) > 8 else 1.0
    )
    water_days = max(2, round(species_info.base_water_days * pot_factor))
    nutrition_days = species_info.base_nutrition_days or 30

    month = now.month
    season = (
        "Winter"
        if month in (12, 1, 2)
        else "Spring"
        if month in (3, 4, 5)
        else "Summer"
        if month in (6, 7, 8)
        else "Autumn"
    )

    placement_advice = (
        f"For {season}, place your {species_info.common_name} in {payload.current_room} "
        f"where it receives roughly {species_info.ideal_sunlight_hours} hours of {species_info.light_type}."
    )

    new_plant = UserPlant(
        user_id=str(current_user.id),
        species_id=payload.selected_species_id,
        common_name=species_info.common_name,
        scientific_name=species_info.scientific_name,
        nickname=payload.nickname or species_info.common_name,
        height_cm=payload.height_cm,
        pot_size_inches=payload.pot_size_inches,
        image_url=payload.temp_image_path.replace("\\", "/"),
        sensitivity_level=species_info.sensitivity_level,
        is_toxic_to_pets=species_info.is_toxic_to_pets,
        ideal_sunlight_hours=species_info.ideal_sunlight_hours,
        recommended_fertilizer=species_info.recommended_fertilizer,
        health_status="Thriving",
        placement={
            "room_name": payload.current_room,
            "season": season,
            "seasonal_advice": placement_advice,
            "coordinates": None,
        },
        current_room=payload.current_room,
        water_interval_days=water_days,
        nutrition_interval_days=nutrition_days,
        next_water_date=now + timedelta(days=water_days),
        next_nutrition_date=now + timedelta(days=nutrition_days),
        next_checkup_date=now + timedelta(days=checkup_days),
        pending_relocation=None,
        history_logs=[
            {
                "timestamp": now.isoformat(),
                "event_type": "PLANT_ADDED",
                "notes": (
                    f"Added {species_info.common_name} "
                    f"({payload.height_cm}cm, {payload.pot_size_inches}\" pot)."
                ),
            }
        ],
    )

    await new_plant.insert()

    return {
        "plant_id": str(new_plant.id),
        "common_name": new_plant.common_name,
        "toxicity_warning": (
            "Keep off floor level (Toxic to pets/kids)"
            if new_plant.is_toxic_to_pets
            else "Pet-safe"
        ),
        "placement_suggestion": placement_advice,
        "schedule": {
            "next_water_date": new_plant.next_water_date,
            "next_nutrition_date": new_plant.next_nutrition_date,
            "next_checkup_date": new_plant.next_checkup_date,
            "fertilizer_guide": new_plant.recommended_fertilizer,
        },
    }


@router.get("/my-plants")
async def get_my_plants(current_user: User = Depends(get_current_user)):
    plants = await UserPlant.find(UserPlant.user_id == str(current_user.id)).to_list()
    serialized = [serialize_plant(plant) for plant in plants]
    return {
        "count": len(serialized),
        "plants": serialized,
    }


@router.get("/{plant_id}")
async def get_single_plant(
    plant_id: PydanticObjectId,
    current_user: User = Depends(get_current_user),
):
    plant = await UserPlant.get(plant_id)
    if not plant or str(plant.user_id) != str(current_user.id):
        raise HTTPException(
            status_code=404, detail="Plant not found in your inventory."
        )

    return serialize_plant(plant)


class DiagnosisResponse(BaseModel):
    condition: str
    confidence: float
    advice: str
    healthy: bool


def evaluate_fsm_transition(
    current_status: str, sensitivity: str, is_healthy: bool, confidence: float
) -> tuple[str, int]:
    """
    Finite State Machine (FSM) for Plant Health Badges & Checkup Intervals:
    - Healthy -> 'Thriving' (7d Sensitive / 30d Hardy)
    - High-confidence disease (>= 0.55) -> 'Recovering' (3-day Recovery Mode)
    - Low-confidence anomaly (< 0.55) -> 'Needs Attention' (5-day checkup)
    """
    if is_healthy:
        new_status = "Thriving"
        next_days = 7 if sensitivity == "Sensitive" else 30
    elif confidence >= 0.55:
        new_status = "Recovering"
        next_days = 3
    else:
        new_status = "Needs Attention"
        next_days = 5

    return new_status, next_days


@router.post("/diagnose", response_model=DiagnosisResponse)
async def diagnose_plant_health(
    plant_id: str = Form(...),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image.")

    try:
        plant = await UserPlant.get(PydanticObjectId(plant_id))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid plant ID format.")

    if not plant or str(plant.user_id) != str(current_user.id):
        raise HTTPException(status_code=404, detail="Plant not found in your garden.")

    image_bytes = await file.read()
    ext = _safe_image_ext(file.filename)
    checkup_path = os.path.join(UPLOAD_DIR, f"checkup_{uuid.uuid4()}.{ext}").replace(
        "\\", "/"
    )
    with open(checkup_path, "wb") as f:
        f.write(image_bytes)

    prediction = await run_in_threadpool(
        disease_inference, image_bytes, plant.species_id
    )

    is_healthy: bool = prediction["healthy"]
    condition: str = prediction["condition"]
    confidence: float = round(float(prediction["confidence"]), 2)
    base_advice: str = prediction["advice"]
    greenness: float = prediction.get("canopy_greenness_pct", 0.0)

    new_status, next_days = evaluate_fsm_transition(
        current_status=plant.health_status,
        sensitivity=plant.sensitivity_level,
        is_healthy=is_healthy,
        confidence=confidence,
    )

    last_checkups = [
        log for log in plant.history_logs if log.get("event_type") == "HEALTH_CHECKUP"
    ]
    history_note = ""
    if last_checkups:
        prev_cond = last_checkups[-1].get("condition")
        prev_healthy = last_checkups[-1].get("healthy", True)
        if not prev_healthy and is_healthy:
            history_note = (
                f"Great progress! Your plant has recovered from {prev_cond}."
            )
        elif prev_cond == condition and not is_healthy:
            history_note = (
                f"Persistent {condition} detected since last checkup. "
                "Continue treatment closely."
            )

    full_advice = f"{base_advice} {history_note}".strip()

    now = datetime.now(timezone.utc)
    plant.health_status = new_status
    plant.next_checkup_date = now + timedelta(days=next_days)
    plant.history_logs.append(
        {
            "timestamp": now.isoformat(),
            "event_type": "HEALTH_CHECKUP",
            "condition": condition,
            "confidence": confidence,
            "canopy_greenness_pct": greenness,
            "health_status_assigned": new_status,
            "healthy": is_healthy,
            "image_url": checkup_path,
            "notes": full_advice,
        }
    )

    await plant.save()

    return DiagnosisResponse(
        condition=condition,
        confidence=confidence,
        advice=full_advice,
        healthy=is_healthy,
    )


class CompleteTaskRequest(BaseModel):
    action_type: str  # "WATER" | "NUTRITION" | "RELOCATE"
    notes: Optional[str] = None


@router.post("/{plant_id}/complete-task")
async def complete_plant_task(
    plant_id: str,
    payload: CompleteTaskRequest,
    current_user: User = Depends(get_current_user),
):
    try:
        oid = PydanticObjectId(plant_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Plant not found")

    plant = await UserPlant.get(oid)
    if not plant or str(plant.user_id) != str(current_user.id):
        raise HTTPException(status_code=404, detail="Plant not found")

    now = datetime.now(timezone.utc)
    action = payload.action_type.strip().upper()

    if action == "WATER":
        interval_days = getattr(plant, "water_interval_days", None) or 7
        plant.next_water_date = now + timedelta(days=interval_days)
        log_note = (payload.notes or "").strip() or "Watered plant"
    elif action == "NUTRITION":
        interval_days = getattr(plant, "nutrition_interval_days", None) or 30
        plant.next_nutrition_date = now + timedelta(days=interval_days)
        log_note = (payload.notes or "").strip() or "Applied liquid fertilizer"
    elif action == "RELOCATE":
        pending = (
            plant.pending_relocation
            if isinstance(plant.pending_relocation, dict)
            else None
        )
        pending_target = (
            pending.get("target_room").strip()
            if pending and isinstance(pending.get("target_room"), str)
            else ""
        )
        notes_target = payload.notes.strip() if isinstance(payload.notes, str) else ""
        target_room = pending_target or notes_target

        if not target_room:
            raise HTTPException(
                status_code=400,
                detail="No target room found in pending_relocation or notes.",
            )

        if not isinstance(plant.placement, dict):
            plant.placement = {}
        plant.placement["room_name"] = target_room
        plant.current_room = target_room
        plant.pending_relocation = None
        log_note = notes_target or f"Relocated plant to {target_room}"
    else:
        raise HTTPException(
            status_code=400,
            detail="Unsupported action_type. Must be WATER, NUTRITION, or RELOCATE.",
        )

    plant.history_logs.insert(
        0,
        {
            "timestamp": now.isoformat(),
            "action": action,
            "notes": log_note,
        },
    )
    await plant.save()
    return serialize_plant(plant)