"""SHA-256 + ECDSA (P-256) protection for safety-critical botanical data.

What is protected
-----------------
``is_toxic_to_pets`` and ``is_toxic_to_children`` on every SpeciesCatalog
entry and on every UserPlant copy of those flags.

How
---
1. The flags are serialised to canonical JSON (sorted keys, no whitespace).
2. A SHA-256 digest of that JSON is stored in ``safety_sha256``.
3. The JSON is signed with an ECDSA P-256 / SHA-256 private key that lives
   outside the database (Vault, env var, or a 0600 key file).
   The DER signature (base64) is stored in ``safety_signature``.

Anyone who edits the flags directly in MongoDB cannot produce a valid
signature, so the API detects the change and **fails closed**: a record whose
signature does not verify is reported as toxic to pets and children, flagged
``safety_verified = False`` and an INTEGRITY_VIOLATION audit event is written.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger("homesense.integrity")

try:  # 'cryptography' is optional at import time so the API still boots without it
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    INTEGRITY_AVAILABLE = True
except Exception:  # pragma: no cover
    INTEGRITY_AVAILABLE = False
    logger.warning(
        "The 'cryptography' package is not installed: ECDSA signing of safety "
        "flags and audit logs is DISABLED."
    )

DEFAULT_KEY_PATH = os.getenv("ECDSA_PRIVATE_KEY_PATH", "app/keys/integrity_ec_p256.pem")

_private_key = None
_public_key = None
_key_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Key management
# ---------------------------------------------------------------------------
def _load_pem_from_vault_or_env() -> Optional[bytes]:
    try:
        from app.security import get_secrets

        pem = get_secrets().get("ECDSA_PRIVATE_KEY_PEM")
        if pem:
            return pem.replace("\\n", "\n").encode()
    except Exception:
        pass  # Vault not reachable / secret not set: fall through
    pem = os.getenv("ECDSA_PRIVATE_KEY_PEM")
    if pem:
        return pem.replace("\\n", "\n").encode()
    return None


def _init_keys() -> None:
    global _private_key, _public_key, _key_id
    if _private_key is not None or not INTEGRITY_AVAILABLE:
        return

    pem = _load_pem_from_vault_or_env()
    if pem is None and os.path.exists(DEFAULT_KEY_PATH):
        with open(DEFAULT_KEY_PATH, "rb") as fh:
            pem = fh.read()

    if pem is not None:
        _private_key = serialization.load_pem_private_key(pem, password=None)
    else:
        _private_key = ec.generate_private_key(ec.SECP256R1())
        os.makedirs(os.path.dirname(DEFAULT_KEY_PATH) or ".", exist_ok=True)
        pem_out = _private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        fd = os.open(DEFAULT_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(pem_out)
        logger.warning(
            "Generated a new ECDSA signing key at %s. Back it up, and prefer "
            "storing it in Vault as ECDSA_PRIVATE_KEY_PEM.",
            DEFAULT_KEY_PATH,
        )

    _public_key = _private_key.public_key()
    der = _public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    _key_id = hashlib.sha256(der).hexdigest()[:16]


def get_key_id() -> Optional[str]:
    _init_keys()
    return _key_id


def get_public_key_pem() -> Optional[str]:
    _init_keys()
    if _public_key is None:
        return None
    return _public_key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


# ---------------------------------------------------------------------------
# Primitive operations
# ---------------------------------------------------------------------------
def canonical_json(payload: Dict[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ecdsa_sign(data: bytes) -> Optional[str]:
    _init_keys()
    if _private_key is None:
        return None
    sig = _private_key.sign(data, ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(sig).decode()


def ecdsa_verify(data: bytes, signature_b64: Optional[str]) -> bool:
    _init_keys()
    if _public_key is None or not signature_b64:
        return False
    try:
        _public_key.verify(
            base64.b64decode(signature_b64), data, ec.ECDSA(hashes.SHA256())
        )
        return True
    except (InvalidSignature, ValueError):
        return False


# ---------------------------------------------------------------------------
# Safety-flag helpers
# ---------------------------------------------------------------------------
def _child_flag(doc: Any) -> bool:
    value = getattr(doc, "is_toxic_to_children", None)
    return bool(doc.is_toxic_to_pets) if value is None else bool(value)


def safety_payload(doc: Any, owner_user_id: Optional[str] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "v": 1,
        "species_id": doc.species_id,
        "is_toxic_to_pets": bool(doc.is_toxic_to_pets),
        "is_toxic_to_children": _child_flag(doc),
    }
    if owner_user_id is not None:  # plants are bound to their owner
        payload["user_id"] = str(owner_user_id)
    return payload


def sign_safety(doc: Any, owner_user_id: Optional[str] = None) -> None:
    """Compute and attach digest + signature to a SpeciesCatalog / UserPlant (in memory)."""
    if not INTEGRITY_AVAILABLE:
        return
    data = canonical_json(safety_payload(doc, owner_user_id))
    doc.safety_sha256 = sha256_hex(data)
    doc.safety_signature = ecdsa_sign(data)
    doc.safety_key_id = get_key_id()


def verify_safety(doc: Any, owner_user_id: Optional[str] = None) -> bool:
    if not INTEGRITY_AVAILABLE:
        return True  # cannot verify; do not break the API
    data = canonical_json(safety_payload(doc, owner_user_id))
    if getattr(doc, "safety_sha256", None) != sha256_hex(data):
        return False
    return ecdsa_verify(data, getattr(doc, "safety_signature", None))


def resolve_safety(doc: Any, owner_user_id: Optional[str] = None) -> Dict[str, Any]:
    """Return the flags the API should expose, failing closed on tampering."""
    ok = verify_safety(doc, owner_user_id)
    if ok:
        return {
            "is_toxic_to_pets": bool(doc.is_toxic_to_pets),
            "is_toxic_to_children": _child_flag(doc),
            "safety_verified": True if INTEGRITY_AVAILABLE else None,
        }
    return {
        "is_toxic_to_pets": True,
        "is_toxic_to_children": True,
        "safety_verified": False,
    }


async def report_violation(doc: Any, kind: str) -> None:
    from app.services.audit import audit_log

    await audit_log(
        action="INTEGRITY_VIOLATION",
        resource_type=kind,
        resource_id=str(getattr(doc, "id", "")),
        outcome="failure",
        details={"species_id": getattr(doc, "species_id", None)},
    )


# ---------------------------------------------------------------------------
# One-time / startup backfill for records created before signing existed
# ---------------------------------------------------------------------------
async def backfill_signatures() -> Dict[str, int]:
    """Sign records that have NO signature yet (trust-on-first-use).

    Records that carry a signature are never re-signed here, so tampering with
    an already-signed record is not "healed". Set
    INTEGRITY_BACKFILL_ON_STARTUP=false once the first run has completed.
    """
    from app.schemas.models import SpeciesCatalog, UserPlant

    counts = {"species": 0, "plants": 0}
    if not INTEGRITY_AVAILABLE:
        return counts

    for sp in await SpeciesCatalog.find({"safety_signature": None}).to_list():
        sign_safety(sp)
        await sp.save()
        counts["species"] += 1

    async for plant in UserPlant.find({"safety_signature": None}):
        sign_safety(plant, owner_user_id=plant.user_id)
        await plant.save()
        counts["plants"] += 1

    if counts["species"] or counts["plants"]:
        from app.services.audit import audit_log

        await audit_log(action="INTEGRITY_BACKFILL", details=counts)
    return counts
