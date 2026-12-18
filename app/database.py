import os
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient
from beanie import init_beanie
from app.schemas.models import User, SpeciesCatalog, UserPlant
from app.security import get_secrets

load_dotenv()

async def init_db():
    mongo_key = get_secrets().get("MONGODB_URL")
    print("This is in db if error occurs 1")
    client = AsyncIOMotorClient(mongo_key)
    print("This is in db if error occurs 1")
    db = client[os.getenv("DATABASE_NAME", "floratwin_db")]
    await init_beanie(
        database=db,
        document_models=[User, SpeciesCatalog, UserPlant]
    )