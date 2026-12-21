"""Admin-only endpoints (RBAC): audit trail, safety-flag management, integrity checks."""
import logging
import os
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.schemas.models import AuditLog, SpeciesCatalog, User, UserPlant
from app.security import ROLE_ADMIN, require_admin
from app.services import integrity
from app.services.audit import audit_log, verify_chain

logger = logging.getLogger("homesense.admin")

router = APIRouter(prefix="/admin", tags=["Admin"])


async def promote_admins_from_env() -> None:
    """Bootstrap: users whose e-mail is in ADMIN_EMAILS (comma separated) become admins."""
    raw = os.getenv("ADMIN_EMAILS", "")
    for email in [e.strip() for e in raw.split(",") if e.strip()]:
        user = await User.find_one(User.email == email)
        if user and user.role != ROLE_ADMIN:
            user.role = ROLE_ADMIN
            await user.save()
            await audit_log(
                "ROLE_GRANTED", actor_id=str(user.id), resource_type="user",
                resource_id=str(user.id), details={"role": ROLE_ADMIN, "via": "ADMIN_EMAILS"},
            )
            logger.info("Granted admin role to %s", email)


class SafetyUpdate(BaseModel):
    is_toxic_to_pets: bool
    is_toxic_to_children: Optional[bool] = None
    reason: str = Field(..., min_length=3, max_length=200)


@router.get("/audit-logs")
async def list_audit_logs(
    limit: int = Query(50, ge=1, le=200),
    skip: int = Query(0, ge=0),
    action: Optional[str] = Query(None, max_length=60),
    admin: User = Depends(require_admin),
):
    query = AuditLog.find(AuditLog.action == action) if action else AuditLog.find_all()
    rows = await query.sort("-seq").skip(skip).limit(limit).to_list()
    return {
        "count": len(rows),
        "entries": [
            {
                "seq": r.seq,
                "timestamp": r.timestamp.isoformat(),
                "actor_id": r.actor_id,
                "actor_role": r.actor_role,
                "action": r.action,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "outcome": r.outcome,
                "ip": r.ip,
                "details": r.details,
                "entry_hash": r.entry_hash,
            }
            for r in rows
        ],
    }


@router.get("/audit-logs/verify")
async def verify_audit_chain(admin: User = Depends(require_admin)):
    """Re-computes the whole hash chain + signatures. Store `head_hash` somewhere
    external (e.g. a ticket / WORM storage) to also detect truncation of the tail."""
    return await verify_chain()


@router.get("/integrity/public-key")
async def integrity_public_key(admin: User = Depends(require_admin)):
    return {"key_id": integrity.get_key_id(), "algorithm": "ECDSA-P256-SHA256",
            "public_key_pem": integrity.get_public_key_pem()}


@router.get("/integrity/check")
async def integrity_check(admin: User = Depends(require_admin)):
    """Scan species + plants and list every record whose safety signature fails."""
    bad_species: List[str] = []
    for sp in await SpeciesCatalog.find_all().to_list():
        if not integrity.verify_safety(sp):
            bad_species.append(sp.species_id)
    bad_plants: List[str] = []
    async for plant in UserPlant.find_all():
        if not integrity.verify_safety(plant, owner_user_id=plant.user_id):
            bad_plants.append(str(plant.id))
    return {
        "signing_available": integrity.INTEGRITY_AVAILABLE,
        "tampered_species": bad_species,
        "tampered_plants": bad_plants,
        "ok": not bad_species and not bad_plants,
    }


@router.put("/species/{species_id}/safety")
async def update_species_safety(
    species_id: str,
    payload: SafetyUpdate,
    request: Request,
    admin: User = Depends(require_admin),
):
    """The ONLY sanctioned way to change toxicity flags: admin-authenticated,
    re-signed, and written to the audit trail."""
    species = await SpeciesCatalog.find_one(SpeciesCatalog.species_id == species_id)
    if not species:
        raise HTTPException(status_code=404, detail="Species not found")

    before = {
        "is_toxic_to_pets": species.is_toxic_to_pets,
        "is_toxic_to_children": species.is_toxic_to_children,
    }
    species.is_toxic_to_pets = payload.is_toxic_to_pets
    species.is_toxic_to_children = (
        payload.is_toxic_to_children
        if payload.is_toxic_to_children is not None
        else payload.is_toxic_to_pets
    )
    integrity.sign_safety(species)
    await species.save()

    # Propagate to existing plants of that species (each re-signed with its owner binding)
    updated = 0
    async for plant in UserPlant.find(UserPlant.species_id == species_id):
        plant.is_toxic_to_pets = species.is_toxic_to_pets
        plant.is_toxic_to_children = species.is_toxic_to_children
        integrity.sign_safety(plant, owner_user_id=plant.user_id)
        await plant.save()
        updated += 1

    await audit_log(
        "SPECIES_SAFETY_UPDATED", actor=admin, resource_type="species_catalog",
        resource_id=species_id, request=request,
        details={"before": before, "after": {
            "is_toxic_to_pets": species.is_toxic_to_pets,
            "is_toxic_to_children": species.is_toxic_to_children},
            "reason": payload.reason, "plants_updated": updated},
    )
    return {"species_id": species_id, "plants_updated": updated, "safety_verified": True}
