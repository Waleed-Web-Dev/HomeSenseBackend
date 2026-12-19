from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm

from app.schemas.models import User, normalize_notification_prefs
from app.schemas.schemas import (
    FCMTokenRequest,
    Token,
    UserCreate,
    UserOnboardingUpdate,
    UserResponse,
)
from app.security import (
    create_access_token,
    get_current_user,
    get_password_hash,
    verify_password,
)
from app.crypto import encrypt_gps
from app.crypto import decrypt_gps
router = APIRouter(prefix="/auth", tags=["Authentication & Onboarding"])


@router.post("/signup", response_model=Token, status_code=status.HTTP_201_CREATED)
async def register_user(user_data: UserCreate):
    existing_user = await User.find_one(User.email == user_data.email)
    if existing_user:
        raise HTTPException(status_code=400, detail="Email is already registered")

    new_user = User(
        full_name=user_data.full_name,
        email=user_data.email,
        hashed_password=get_password_hash(user_data.password),
        gps_lat=user_data.gps_lat,
        gps_lon=user_data.gps_lon,
        city_name=user_data.city_name,
        has_pets=user_data.has_pets,
        has_children=user_data.has_children,
        gps_enc=encrypt_gps(user_data.gps_lat, user_data.gps_lon),
    )
    await new_user.insert()

    access_token = create_access_token(data={"sub": str(new_user.id)})
    return {"access_token": access_token, "token_type": "bearer", "user": new_user}


@router.post("/login", response_model=Token)
async def login_user(form_data: OAuth2PasswordRequestForm = Depends()):
    user = await User.find_one(User.email == form_data.username)
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )

    access_token = create_access_token(data={"sub": str(user.id)})
    return {"access_token": access_token, "token_type": "bearer", "user": user}


def _apply_onboarding_updates(user: User, payload: UserOnboardingUpdate) -> None:
    update_data = payload.model_dump(exclude_unset=True)
    incoming_prefs = update_data.pop("notification_prefs", None)

    for field, value in update_data.items():
        setattr(user, field, value)

    if incoming_prefs is not None:
        merged_prefs = normalize_notification_prefs(user.notification_prefs)
        normalized_incoming = normalize_notification_prefs(incoming_prefs)
        # Only overlay keys that were explicitly supplied (or translated from legacy keys)
        legacy_to_canonical = {
            "mute_routine_watering": "remind_watering",
            "relocation_alerts": "remind_seasonal",
            "recovery_mode_alerts": "remind_recovery",
            "nutrition_reminders": "remind_nutrition",
            "health_checkup_prompts": "remind_checkup",
        }
        explicit_keys = set()
        for key in incoming_prefs.keys():
            explicit_keys.add(legacy_to_canonical.get(key, key))

        for key in explicit_keys:
            if key in normalized_incoming:
                merged_prefs[key] = normalized_incoming[key]

        user.notification_prefs = merged_prefs


@router.put("/onboarding-context", response_model=UserResponse)
async def update_onboarding_context(
    context_data: UserOnboardingUpdate,
    current_user: User = Depends(get_current_user),
):
    _apply_onboarding_updates(current_user, context_data)
    await current_user.save()
    return current_user


# @router.get("/me", response_model=UserResponse)
# async def get_my_profile(current_user: User = Depends(get_current_user)):
#     return current_user

@router.get("/me", response_model=UserResponse)
async def get_my_profile(current_user: User = Depends(get_current_user)):
    lat, lon = decrypt_gps(current_user.gps_enc)
    user_data = current_user.model_dump()
    user_data["gps_lat"] = lat
    user_data["gps_lon"] = lon
    return user_data

@router.patch("/onboarding", response_model=UserResponse)
async def update_user_onboarding(
    payload: UserOnboardingUpdate,
    current_user: User = Depends(get_current_user),
):
    _apply_onboarding_updates(current_user, payload)
    await current_user.save()
    return current_user


@router.post("/users/fcm-token")
async def save_fcm_token(
    payload: FCMTokenRequest,
    current_user: User = Depends(get_current_user),
):
    token = payload.fcm_token.strip() if isinstance(payload.fcm_token, str) else ""
    if not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="fcm_token must be a non-empty string",
        )

    current_user.fcm_token = token
    await current_user.save()
    return {"status": "token_registered"}