"""Tamper-evident audit log: SHA-256 hash chain + ECDSA signature per entry."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pymongo.errors import DuplicateKeyError

from app.schemas.models import AuditLog
from app.services import integrity

logger = logging.getLogger("homesense.audit")

GENESIS_HASH = "0" * 64
_lock = asyncio.Lock()


def _fmt_ts(ts: datetime) -> str:
    """Millisecond-precision UTC string (MongoDB stores datetimes at ms precision)."""
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def _clean(details: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return json.loads(json.dumps(details or {}, default=str))


def _entry_material(prev_hash: str, e: Dict[str, Any]) -> bytes:
    body = {
        "seq": e["seq"],
        "ts": e["ts"],
        "actor_id": e["actor_id"],
        "actor_role": e["actor_role"],
        "action": e["action"],
        "resource_type": e["resource_type"],
        "resource_id": e["resource_id"],
        "outcome": e["outcome"],
        "ip": e["ip"],
        "details": e["details"],
    }
    return prev_hash.encode() + integrity.canonical_json(body)


async def audit_log(
    action: str,
    actor: Any = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    outcome: str = "success",
    request: Any = None,
    details: Optional[Dict[str, Any]] = None,
    actor_id: Optional[str] = None,
) -> None:
    """Append an entry. Never raises: auditing must not take the API down."""
    try:
        ip = request.client.host if request is not None and request.client else None
        a_id = actor_id or (str(actor.id) if actor is not None else None)
        a_role = getattr(actor, "role", None) if actor is not None else None
        clean_details = _clean(details)

        async with _lock:
            for _ in range(5):
                last = await AuditLog.find_all().sort("-seq").limit(1).to_list()
                prev_hash = last[0].entry_hash if last else GENESIS_HASH
                seq = (last[0].seq + 1) if last else 1
                now = datetime.now(timezone.utc)
                ms = now.replace(microsecond=(now.microsecond // 1000) * 1000)
                material = {
                    "seq": seq,
                    "ts": _fmt_ts(ms),
                    "actor_id": a_id,
                    "actor_role": a_role,
                    "action": action,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "outcome": outcome,
                    "ip": ip,
                    "details": clean_details,
                }
                data = _entry_material(prev_hash, material)
                entry = AuditLog(
                    seq=seq,
                    timestamp=ms,
                    actor_id=a_id,
                    actor_role=a_role,
                    action=action,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    outcome=outcome,
                    ip=ip,
                    details=clean_details,
                    prev_hash=prev_hash,
                    entry_hash=integrity.sha256_hex(data),
                    signature=integrity.ecdsa_sign(data),
                    key_id=integrity.get_key_id(),
                )
                try:
                    await entry.insert()
                    return
                except DuplicateKeyError:
                    continue  # another worker took this seq; re-read the head
    except Exception:
        logger.exception("Failed to write audit log entry for %s", action)


async def verify_chain(limit: Optional[int] = None) -> Dict[str, Any]:
    """Re-compute every hash and signature; report the first break, if any."""
    prev_hash = GENESIS_HASH
    expected_seq = 1
    checked = 0
    async for e in AuditLog.find_all().sort("+seq"):
        material = {
            "seq": e.seq,
            "ts": _fmt_ts(e.timestamp),
            "actor_id": e.actor_id,
            "actor_role": e.actor_role,
            "action": e.action,
            "resource_type": e.resource_type,
            "resource_id": e.resource_id,
            "outcome": e.outcome,
            "ip": e.ip,
            "details": _clean(e.details),
        }
        problem = None
        if e.seq != expected_seq:
            problem = "sequence gap (entry deleted or inserted)"
        elif e.prev_hash != prev_hash:
            problem = "prev_hash does not match previous entry"
        else:
            data = _entry_material(e.prev_hash, material)
            if integrity.sha256_hex(data) != e.entry_hash:
                problem = "entry content was modified"
            elif integrity.INTEGRITY_AVAILABLE and not integrity.ecdsa_verify(
                data, e.signature
            ):
                problem = "signature invalid"
        if problem:
            return {"valid": False, "checked": checked, "first_bad_seq": e.seq, "reason": problem}
        prev_hash = e.entry_hash
        expected_seq += 1
        checked += 1
        if limit and checked >= limit:
            break
    return {"valid": True, "checked": checked, "head_hash": prev_hash}
