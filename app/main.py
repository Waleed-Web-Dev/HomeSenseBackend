import os
import traceback
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.routers import weather

from app.database import init_db
from app.middleware.rate_limiter import RateLimitMiddleware
from app.routers import auth, notification, plants
from app.routers import admin, auth, notification, plants
from app.services.notifier import (
    check_and_send_plant_reminders,
    run_weather_relocation_check,
)
from app.services.vision_inference import (
    init_disease_model,
    init_species_model,
    ml_models,
)

scheduler = AsyncIOScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize MongoDB + Beanie models and ML runtimes on startup
    await init_db()
    await admin.promote_admins_from_env()
    init_species_model()
    init_disease_model()

    weather_interval_hours = max(
        1, int(os.getenv("WEATHER_CHECK_INTERVAL_HOURS", "6"))
    )
    scheduler.add_job(
        check_and_send_plant_reminders,
        "interval",
        hours=1,
        id="hourly_care_reminders",
        replace_existing=True,
    )
    scheduler.add_job(
        run_weather_relocation_check,
        "interval",
        hours=weather_interval_hours,
        id="weather_relocation_check",
        replace_existing=True,
    )
    scheduler.start()
    yield
    ml_models.clear()
    scheduler.shutdown()


app = FastAPI(
    title="FloraTwin AI Backend",
    description="MongoDB + FastAPI Backend for Plant Identification, Weather Care, and Smart Checkups",
    version="1.0.0",
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    print(f"\n❌ [422 VALIDATION ERROR] {request.method} {request.url}")
    print(f"Details: {exc.errors()}\n")
    return JSONResponse(status_code=422, content={"detail": exc.errors()})


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    print(f"\n⚠️ [HTTP {exc.status_code}] {request.method} {request.url} -> {exc.detail}\n")
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    print(f"\n🔥 [500 SERVER CRASH] {request.method} {request.url}")
    traceback.print_exc()
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


raw_cors_origins = os.getenv("CORS_ORIGINS", "*").strip()
cors_origins = (
    ["*"]
    if raw_cors_origins == "*"
    else [origin.strip() for origin in raw_cors_origins.split(",") if origin.strip()]
)
allow_credentials = cors_origins != ["*"]

app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
        "X-RateLimit-Reset",
        "X-RateLimit-Tier",
        "X-RateLimit-Scope",
        "Retry-After",
    ],
)

app.include_router(auth.router)
app.include_router(plants.router)
app.include_router(notification.router)
app.include_router(admin.router)

app.include_router(weather.router)

@app.get("/")
async def health_check():
    return {
        "status": "online",
        "database": "MongoDB",
        "message": "FloraTwin AI API is running",
    }


@app.get("/health")
async def liveness_probe():
    return {"status": "ok"}