import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from app.security import get_secrets
from app.security import get_current_user  # Your existing JWT dependency

router = APIRouter(prefix="/weather", tags=["Weather Proxy"])

def _truncate_coord(value: float) -> float:
    # 2 decimal places ≈ 1.1 km grid (satisfies ~1 km GPS truncation)
    return round(value, 2)

@router.get("/current")
async def get_current_weather(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    
    units: str = Query("metric", pattern="^(metric|imperial|standard)$"),
    user=Depends(get_current_user),
):
    owm_key = get_secrets().get("OWM_API_KEY")
    if not owm_key:
        raise HTTPException(status_code=500, detail="Weather service not configured")

    params = {
        "lat": _truncate_coord(lat),
        "lon": _truncate_coord(lon),
        "units": units,
        "appid": owm_key,
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get("https://api.openweathermap.org/data/2.5/weather", params=params)
        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail="Upstream weather error")
        return resp.json()

@router.get("/reverse-geocode")
async def reverse_geocode(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    limit: int = Query(1, ge=1, le=5),
    user=Depends(get_current_user),
):
    owm_key = get_secrets().get("OWM_API_KEY")
    if not owm_key:
        raise HTTPException(status_code=500, detail="Geocoding service not configured")

    params = {
        "lat": _truncate_coord(lat),
        "lon": _truncate_coord(lon),
        "limit": limit,
        "appid": owm_key,
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get("https://api.openweathermap.org/geo/1.0/reverse", params=params)
        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail="Upstream geocoding error")
        return resp.json()