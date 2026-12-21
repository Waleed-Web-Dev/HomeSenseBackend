import logging
import os

from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient
from beanie import init_beanie
from app.schemas.models import User, SpeciesCatalog, UserPlant, AuditLog
from app.security import get_secrets

load_dotenv()

logger = logging.getLogger("homesense.db")

NUM = ["double", "int", "long", "decimal"]

# MongoDB $jsonSchema validators (database-level constraints).
# validationLevel="moderate": existing documents that already violate a rule are
# left alone until they are modified, so this cannot break current data.
_VALIDATORS = {
    "users": {
        "bsonType": "object",
        "required": ["full_name", "email", "hashed_password"],
        "properties": {
            "email": {"bsonType": "string", "maxLength": 254},
            "full_name": {"bsonType": "string", "maxLength": 100},
            "hashed_password": {"bsonType": "string", "minLength": 20},
            "role": {"enum": ["user", "admin"]},
            "gps_lat": {"bsonType": ["null", *NUM], "minimum": -90, "maximum": 90},
            "gps_lon": {"bsonType": ["null", *NUM], "minimum": -180, "maximum": 180},
            "has_pets": {"bsonType": "bool"},
            "has_children": {"bsonType": "bool"},
            "mfa_enabled": {"bsonType": "bool"},
        },
    },
    "user_plants": {
        "bsonType": "object",
        "required": ["user_id", "species_id", "is_toxic_to_pets"],
        "properties": {
            "user_id": {"bsonType": "string", "minLength": 24, "maxLength": 24},
            "species_id": {"bsonType": "string", "maxLength": 100},
            "is_toxic_to_pets": {"bsonType": "bool"},
            "height_cm": {"bsonType": NUM, "minimum": 0, "maximum": 1000},
            "pot_size_inches": {"bsonType": NUM, "minimum": 0, "maximum": 100},
            "water_interval_days": {"bsonType": NUM, "minimum": 1, "maximum": 365},
            "nutrition_interval_days": {"bsonType": NUM, "minimum": 1, "maximum": 730},
        },
    },
    "species_catalog": {
        "bsonType": "object",
        "required": ["species_id", "is_toxic_to_pets"],
        "properties": {
            "species_id": {"bsonType": "string", "maxLength": 100},
            "is_toxic_to_pets": {"bsonType": "bool"},
            "is_toxic_to_children": {"bsonType": ["null", "bool"]},
        },
    },
}


async def apply_db_constraints(db) -> None:
    """Install JSON-schema validators. Failures are logged, never fatal."""
    existing = set(await db.list_collection_names())
    for name, schema in _VALIDATORS.items():
        try:
            if name in existing:
                await db.command(
                    {
                        "collMod": name,
                        "validator": {"$jsonSchema": schema},
                        "validationLevel": "moderate",
                        "validationAction": "error",
                    }
                )
            else:
                await db.create_collection(
                    name,
                    validator={"$jsonSchema": schema},
                    validationLevel="moderate",
                    validationAction="error",
                )
        except Exception as exc:  # e.g. insufficient privileges, old server
            logger.warning("Could not apply DB validator to %s: %s", name, exc)


async def init_db():
    mongo_key = get_secrets().get("MONGODB_URL")
    client = AsyncIOMotorClient(mongo_key)
    db = client[os.getenv("DATABASE_NAME", "floratwin_db")]
    await apply_db_constraints(db)
    await init_beanie(
        database=db,
        document_models=[User, SpeciesCatalog, UserPlant, AuditLog],
    )

    # Sign any safety-critical records that predate signing (TOFU, see integrity.py)
    if os.getenv("INTEGRITY_BACKFILL_ON_STARTUP", "true").lower() == "true":
        try:
            from app.services.integrity import backfill_signatures

            await backfill_signatures()
        except Exception:
            logger.exception("Safety-signature backfill failed")
