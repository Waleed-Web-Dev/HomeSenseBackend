import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from app.schemas.models import (
    CandidatePlant,
    ConfirmPlantRequest,
    IdentificationResponse,
    SpeciesCatalog,
    User,
    UserPlant,
)
from app.schemas.schemas import PlacementUpdate, validate_room_name
from app.security import get_current_user
from app.services import integrity
from app.services.audit import audit_log
from app.services.disease_inference import disease_inference
from app.services.privacy import strip_exif
from app.services.vision_inference import CONFIDENCE_THRESHOLD, run_species_inference

router = APIRouter(prefix="/plants", tags=["Plants"])
UPLOAD_DIR = "uploads/plants"
os.makedirs(UPLOAD_DIR, exist_ok=True)


ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "heic", "heif", "gif"}


MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


def _looks_like_image(data: bytes) -> bool:
    """Check magic bytes so a renamed non-image cannot be stored."""
    return (
        data.startswith(b"\xff\xd8\xff")  # JPEG
        or data.startswith(b"\x89PNG\r\n\x1a\n")  # PNG
        or data.startswith((b"GIF87a", b"GIF89a"))  # GIF
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")  # WEBP
        or data[4:8] == b"ftyp"  # HEIC / HEIF
    )


async def _read_validated_image(file: UploadFile) -> bytes:
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image.")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Image is too large (max 10 MB).")
    if not data or not _looks_like_image(data):
        raise HTTPException(status_code=400, detail="File content is not a valid image.")
    try:
        # Privacy: re-encode as a clean JPEG so no EXIF/GPS/device metadata is
        # ever stored or passed to the AI models.
        return await run_in_threadpool(strip_exif, data)
    except ValueError:
        raise HTTPException(status_code=400, detail="File content is not a valid image.")


def _user_upload_dir(user: User) -> str:
    """Each user's photos live in their own folder: uploads/plants/<user_id>/"""
    path = os.path.join(UPLOAD_DIR, str(user.id)).replace("\\", "/")
    os.makedirs(path, exist_ok=True)
    return path


def _is_inside(path: str, directory: str) -> bool:
    real_path = os.path.realpath(path)
    real_dir = os.path.realpath(directory)
    return real_path == real_dir or real_path.startswith(real_dir + os.sep)


def _require_owned_upload(temp_path: str, user: User) -> str:
    """BOLA guard: a client may only attach an image THEY uploaded."""
    normalized = temp_path.replace("\\", "/")
    if not _is_inside(normalized, os.path.join(UPLOAD_DIR, str(user.id))) or not os.path.isfile(
        normalized
    ):
        raise HTTPException(status_code=400, detail="Invalid or unknown image reference.")
    return normalized


async def get_owned_plant(plant_id: str, user: User) -> UserPlant:
    """Load a plant only if it belongs to ``user``. Same 404 for missing and foreign
    plants so object IDs cannot be probed."""
    try:
        oid = PydanticObjectId(plant_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Plant not found")
    plant = await UserPlant.get(oid)
    if not plant or str(plant.user_id) != str(user.id):
        await audit_log(
            "PLANT_ACCESS_DENIED", actor=user, resource_type="plant",
            resource_id=str(plant_id), outcome="denied",
        )
        raise HTTPException(status_code=404, detail="Plant not found")
    return plant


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

    # Safety-critical flags: verified against the ECDSA signature, fail-closed
    data.update(integrity.resolve_safety(plant, owner_user_id=plant.user_id))
    for internal in ("safety_sha256", "safety_signature", "safety_key_id"):
        data.pop(internal, None)

    if not isinstance(data.get("placement"), dict):
        data["placement"] = {}
    if not data.get("current_room"):
        data["current_room"] = data["placement"].get("room_name")
    data.setdefault("pending_relocation", plant.pending_relocation)
    return data


@router.post("/upload-identify", response_model=IdentificationResponse)
async def upload_and_identify_plant(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    image_bytes = await _read_validated_image(file)
    ext = "jpg"  # strip_exif always re-encodes as JPEG
    temp_path = os.path.join(
        _user_upload_dir(current_user), f"{uuid.uuid4()}.{ext}"
    ).replace("\\", "/")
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
            safety = integrity.resolve_safety(catalog_doc)
            if safety["safety_verified"] is False:
                await integrity.report_violation(catalog_doc, "species_catalog")
            humidity_str = (
                "High (50-70%)"
                if catalog_doc.sensitivity_level == "Sensitive"
                else "Moderate (40-50%)"
            )
            toxic_any = safety["is_toxic_to_pets"] or safety["is_toxic_to_children"]
            toxic_msg = (
                f"{catalog_doc.common_name} is toxic to pets and children if ingested."
                if toxic_any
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
                    is_toxic_to_pets=safety["is_toxic_to_pets"],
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
    request: Request,
    current_user: User = Depends(get_current_user),
):
    image_path = _require_owned_upload(payload.temp_image_path, current_user)

    species_info = await SpeciesCatalog.find_one(
        SpeciesCatalog.species_id == payload.selected_species_id
    )
    if not species_info:
        raise HTTPException(
            status_code=404, detail="Selected species not found in catalog."
        )

    # The catalog record's safety flags must verify before we copy them to a plant.
    catalog_safety = integrity.resolve_safety(species_info)
    if catalog_safety["safety_verified"] is False:
        await integrity.report_violation(species_info, "species_catalog")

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
        image_url=image_path,
        sensitivity_level=species_info.sensitivity_level,
        is_toxic_to_pets=catalog_safety["is_toxic_to_pets"],
        is_toxic_to_children=catalog_safety["is_toxic_to_children"],
        ideal_sunlight_hours=species_info.ideal_sunlight_hours,
        recommended_fertilizer=species_info.recommended_fertilizer,
        health_status="Thriving",
        placement={
            "room_name": payload.current_room,
            "season": season,
            "seasonal_advice": placement_advice,
            "coordinates": None,
            **(
                {"window_azimuth_deg": payload.window_azimuth_deg}
                if payload.window_azimuth_deg is not None
                else {}
            ),
            **(
                {"sun_elevation_deg": payload.sun_elevation_deg}
                if payload.sun_elevation_deg is not None
                else {}
            ),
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

    # Sign the (owner-bound) safety flags before they are persisted
    integrity.sign_safety(new_plant, owner_user_id=new_plant.user_id)
    await new_plant.insert()
    await audit_log(
        "PLANT_CREATED", actor=current_user, resource_type="plant",
        resource_id=str(new_plant.id), request=request,
        details={"species_id": payload.selected_species_id},
    )

    return {
        "plant_id": str(new_plant.id),
        "common_name": new_plant.common_name,
        "toxicity_warning": (
            "Keep off floor level (Toxic to pets/kids)"
            if (new_plant.is_toxic_to_pets or new_plant.is_toxic_to_children)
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
    plant_id: str,
    current_user: User = Depends(get_current_user),
):
    plant = await get_owned_plant(plant_id, current_user)
    plant_data = serialize_plant(plant)
    if plant_data.get("safety_verified") is False:
        await integrity.report_violation(plant, "user_plant")
    return plant_data


@router.get("/{plant_id}/photo")
async def get_plant_photo(
    plant_id: str,
    checkup_index: Optional[int] = None,
    current_user: User = Depends(get_current_user),
):
    """Serve a plant photo, only to the plant's owner."""
    plant = await get_owned_plant(plant_id, current_user)

    path = plant.image_url
    if checkup_index is not None:
        photos = [
            log.get("image_url")
            for log in plant.history_logs
            if isinstance(log, dict) and log.get("image_url")
        ]
        if checkup_index < 0 or checkup_index >= len(photos):
            raise HTTPException(status_code=404, detail="Photo not found")
        path = photos[checkup_index]

    if not path or not _is_inside(path, UPLOAD_DIR) or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Photo not found")
    return FileResponse(path)


@router.put("/{plant_id}/placement")
async def update_plant_placement(
    plant_id: str,
    payload: PlacementUpdate,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Update room + solar geometry (azimuth 0-360, elevation 0-90, ...)."""
    plant = await get_owned_plant(plant_id, current_user)
    placement = dict(plant.placement) if isinstance(plant.placement, dict) else {}
    placement.update(payload.model_dump(exclude_none=True))
    plant.placement = placement
    plant.current_room = payload.room_name
    await plant.save()
    await audit_log(
        "PLANT_PLACEMENT_UPDATED", actor=current_user, resource_type="plant",
        resource_id=str(plant.id), request=request,
        details=payload.model_dump(exclude_none=True),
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
    plant = await get_owned_plant(plant_id, current_user)

    image_bytes = await _read_validated_image(file)
    ext = "jpg"  # strip_exif always re-encodes as JPEG
    checkup_path = os.path.join(
        _user_upload_dir(current_user), f"checkup_{uuid.uuid4()}.{ext}"
    ).replace("\\", "/")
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
    action_type: str = Field(..., min_length=1, max_length=20)  # WATER | NUTRITION | RELOCATE
    notes: Optional[str] = Field(default=None, max_length=300)

    @field_validator("notes")
    @classmethod
    def _notes_clean(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and any(ord(c) < 32 and c not in "\n\t" for c in v):
            raise ValueError("control characters are not allowed")
        return v


@router.post("/{plant_id}/complete-task")
async def complete_plant_task(
    plant_id: str,
    payload: CompleteTaskRequest,
    current_user: User = Depends(get_current_user),
):
    plant = await get_owned_plant(plant_id, current_user)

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
        try:
            target_room = validate_room_name(target_room)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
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