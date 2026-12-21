from datetime import datetime, timedelta, timezone
from typing import Union

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm

from app.schemas.models import User, normalize_notification_prefs
from app.schemas.schemas import (
    FCMTokenRequest,
    MfaChallengeResponse,
    MfaCodeRequest,
    MfaDisableRequest,
    MfaEnableResponse,
    MfaSetupResponse,
    MfaVerifyLoginRequest,
    Token,
    UserCreate,
    UserOnboardingUpdate,
    UserResponse,
)
from app.security import (
    LOCKOUT_MINUTES,
    MAX_FAILED_LOGINS,
    build_otpauth_uri,
    burn_dummy_verify,
    create_access_token,
    create_mfa_challenge_token,
    decode_mfa_challenge_token,
    decrypt_secret,
    encrypt_secret,
    generate_backup_codes,
    generate_totp_secret,
    get_current_user,
    get_password_hash,
    hash_backup_code,
    verify_and_maybe_rehash,
    verify_password,
    verify_totp,
)
from app.crypto import encrypt_gps
from app.crypto import decrypt_gps
from app.services.audit import audit_log

router = APIRouter(prefix="/auth", tags=["Authentication & Onboarding"])




@router.post("/signup", response_model=Token, status_code=status.HTTP_201_CREATED)
async def register_user(user_data: UserCreate, request: Request):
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
    await audit_log(
        "USER_SIGNUP", actor=new_user, resource_type="user",
        resource_id=str(new_user.id), request=request,
    )

    access_token = create_access_token(data={"sub": str(new_user.id)})
    return {"access_token": access_token, "token_type": "bearer", "user": new_user}


def _is_locked(user: User) -> bool:
    if user.locked_until is None:
        return False
    locked_until = user.locked_until
    if locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=timezone.utc)
    return locked_until > datetime.now(timezone.utc)


async def _register_failed_login(user: User) -> None:
    user.failed_login_count = (user.failed_login_count or 0) + 1
    if user.failed_login_count >= MAX_FAILED_LOGINS:
        user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=LOCKOUT_MINUTES)
        user.failed_login_count = 0
    await user.save()


async def _clear_failed_logins(user: User) -> None:
    if user.failed_login_count or user.locked_until:
        user.failed_login_count = 0
        user.locked_until = None
        await user.save()


def _issue_session(user: User) -> dict:
    return {
        "access_token": create_access_token(data={"sub": str(user.id)}),
        "token_type": "bearer",
        "user": user,
    }


async def _check_second_factor(user: User, code: str) -> bool:
    """Accept a TOTP code (with replay protection) or a single-use backup code."""
    if not user.mfa_secret_enc:
        return False
    step = verify_totp(
        decrypt_secret(user.mfa_secret_enc), code, user.mfa_last_used_step
    )
    if step is not None:
        user.mfa_last_used_step = step
        await user.save()
        return True

    hashed = hash_backup_code(code)
    if hashed in user.mfa_backup_code_hashes:
        user.mfa_backup_code_hashes = [h for h in user.mfa_backup_code_hashes if h != hashed]
        await user.save()
        return True
    return False


@router.post("/login", response_model=Union[Token, MfaChallengeResponse])
async def login_user(
    request: Request, form_data: OAuth2PasswordRequestForm = Depends()
):
    user = await User.find_one(User.email == form_data.username)
    invalid = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Incorrect email or password",
    )

    if not user:
        burn_dummy_verify(form_data.password)  # equalise timing
        await audit_log(
            "LOGIN_FAILED", outcome="denied", request=request,
            details={"reason": "unknown_email"},
        )
        raise invalid

    if _is_locked(user):
        await audit_log(
            "LOGIN_BLOCKED", actor=user, resource_type="user",
            resource_id=str(user.id), outcome="denied", request=request,
            details={"reason": "account_locked"},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
        )

    valid, new_hash = verify_and_maybe_rehash(form_data.password, user.hashed_password)
    if not valid:
        await _register_failed_login(user)
        await audit_log(
            "LOGIN_FAILED", actor=user, resource_type="user",
            resource_id=str(user.id), outcome="denied", request=request,
            details={"reason": "bad_password"},
        )
        raise invalid

    # Transparent hash upgrade (older / weaker parameters -> current Argon2id policy)
    if new_hash:
        user.hashed_password = new_hash
        await user.save()

    if user.mfa_enabled:
        await audit_log(
            "LOGIN_MFA_CHALLENGE", actor=user, resource_type="user",
            resource_id=str(user.id), request=request,
        )
        return {"mfa_required": True, "mfa_token": create_mfa_challenge_token(str(user.id)),
                "token_type": "mfa_challenge"}

    await _clear_failed_logins(user)
    await audit_log(
        "LOGIN_SUCCESS", actor=user, resource_type="user",
        resource_id=str(user.id), request=request,
    )
    return _issue_session(user)


@router.post("/mfa/verify-login", response_model=Token)
async def mfa_verify_login(payload: MfaVerifyLoginRequest, request: Request):
    user_id = decode_mfa_challenge_token(payload.mfa_token)
    try:
        user = await User.get(PydanticObjectId(user_id))
    except Exception:
        user = None
    if not user or not user.mfa_enabled:
        raise HTTPException(status_code=401, detail="MFA challenge expired or invalid")

    if _is_locked(user):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
        )

    if not await _check_second_factor(user, payload.code):
        await _register_failed_login(user)
        await audit_log(
            "MFA_FAILED", actor=user, resource_type="user",
            resource_id=str(user.id), outcome="denied", request=request,
        )
        raise HTTPException(status_code=401, detail="Invalid verification code")

    await _clear_failed_logins(user)
    await audit_log(
        "LOGIN_SUCCESS", actor=user, resource_type="user",
        resource_id=str(user.id), request=request, details={"mfa": True},
    )
    return _issue_session(user)


@router.post("/mfa/setup", response_model=MfaSetupResponse)
async def mfa_setup(
    request: Request, current_user: User = Depends(get_current_user)
):
    """Step 1: create a (not yet active) TOTP secret to scan / type into an authenticator app."""
    if current_user.mfa_enabled:
        raise HTTPException(status_code=400, detail="MFA is already enabled.")
    secret = generate_totp_secret()
    current_user.mfa_secret_enc = encrypt_secret(secret)
    current_user.mfa_last_used_step = None
    await current_user.save()
    await audit_log(
        "MFA_SETUP_STARTED", actor=current_user, resource_type="user",
        resource_id=str(current_user.id), request=request,
    )
    return {"secret": secret, "otpauth_uri": build_otpauth_uri(secret, current_user.email)}


@router.post("/mfa/enable", response_model=MfaEnableResponse)
async def mfa_enable(
    payload: MfaCodeRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Step 2: prove the authenticator works, then switch MFA on and issue backup codes."""
    if current_user.mfa_enabled:
        raise HTTPException(status_code=400, detail="MFA is already enabled.")
    if not current_user.mfa_secret_enc:
        raise HTTPException(status_code=400, detail="Call /auth/mfa/setup first.")

    step = verify_totp(decrypt_secret(current_user.mfa_secret_enc), payload.code)
    if step is None:
        await audit_log(
            "MFA_ENABLE_FAILED", actor=current_user, resource_type="user",
            resource_id=str(current_user.id), outcome="denied", request=request,
        )
        raise HTTPException(status_code=400, detail="Invalid verification code")

    plain_codes, hashed_codes = generate_backup_codes()
    current_user.mfa_enabled = True
    current_user.mfa_last_used_step = step
    current_user.mfa_backup_code_hashes = hashed_codes
    await current_user.save()
    await audit_log(
        "MFA_ENABLED", actor=current_user, resource_type="user",
        resource_id=str(current_user.id), request=request,
    )
    return {"mfa_enabled": True, "backup_codes": plain_codes}


@router.post("/mfa/disable")
async def mfa_disable(
    payload: MfaDisableRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    if not current_user.mfa_enabled:
        raise HTTPException(status_code=400, detail="MFA is not enabled.")
    if not verify_password(payload.password, current_user.hashed_password):
        raise HTTPException(status_code=401, detail="Incorrect password")
    if not await _check_second_factor(current_user, payload.code):
        await audit_log(
            "MFA_DISABLE_FAILED", actor=current_user, resource_type="user",
            resource_id=str(current_user.id), outcome="denied", request=request,
        )
        raise HTTPException(status_code=401, detail="Invalid verification code")

    current_user.mfa_enabled = False
    current_user.mfa_secret_enc = None
    current_user.mfa_backup_code_hashes = []
    current_user.mfa_last_used_step = None
    await current_user.save()
    await audit_log(
        "MFA_DISABLED", actor=current_user, resource_type="user",
        resource_id=str(current_user.id), request=request,
    )
    return {"mfa_enabled": False}


def _serialize_user_response(user: User) -> dict:
    lat, lon = decrypt_gps(user.gps_enc)
    user_data = user.model_dump()
    user_data["gps_lat"] = lat
    user_data["gps_lon"] = lon
    return user_data


def _apply_onboarding_updates(user: User, payload: UserOnboardingUpdate) -> None:
    update_data = payload.model_dump(exclude_unset=True)
    incoming_prefs = update_data.pop("notification_prefs", None)
    incoming_lat = update_data.pop("gps_lat", None)
    incoming_lon = update_data.pop("gps_lon", None)

    for field, value in update_data.items():
        setattr(user, field, value)

    if incoming_lat is not None and incoming_lon is not None:
        user.gps_enc = encrypt_gps(incoming_lat, incoming_lon)
        # Ensure plaintext fields stay cleared on the document if still defined on User
        if hasattr(user, "gps_lat"):
            user.gps_lat = None
        if hasattr(user, "gps_lon"):
            user.gps_lon = None


# @router.put("/onboarding-context", response_model=UserResponse)
# async def update_onboarding_context(
#     context_data: UserOnboardingUpdate,
#     current_user: User = Depends(get_current_user),
# ):
#     _apply_onboarding_updates(current_user, context_data)
#     await current_user.save()
#     return current_user


@router.put("/onboarding-context", response_model=UserResponse)
async def update_onboarding_context(
    context_data: UserOnboardingUpdate,
    current_user: User = Depends(get_current_user),
):
    _apply_onboarding_updates(current_user, context_data)
    await current_user.save()
    return _serialize_user_response(current_user)


@router.patch("/onboarding", response_model=UserResponse)
async def update_user_onboarding(
    payload: UserOnboardingUpdate,
    current_user: User = Depends(get_current_user),
):
    _apply_onboarding_updates(current_user, payload)
    await current_user.save()
    return _serialize_user_response(current_user)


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

# @router.patch("/onboarding", response_model=UserResponse)
# async def update_user_onboarding(
#     payload: UserOnboardingUpdate,
#     current_user: User = Depends(get_current_user),
# ):
#     _apply_onboarding_updates(current_user, payload)
#     await current_user.save()
#     return current_user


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