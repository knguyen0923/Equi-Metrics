# All /auth/* endpoints: signup, login, "who am I", and the three
# password-recovery flows (forgot / reset / change).
import logging
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pymongo.errors import DuplicateKeyError

from app.config import settings
from app.db import get_users_collection
from app.email import send_reset_email
from app.models.user import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    TokenOut,
    UserCreate,
    UserLogin,
    UserOut,
)
from app.rate_limit import limiter
from app.security import (
    create_access_token,
    generate_reset_token,
    get_current_user,
    hash_password,
    hash_reset_token,
    verify_password,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


def _user_out(doc: dict) -> UserOut:
    """Converts a raw Mongo user document into the public UserOut shape."""
    return UserOut(
        id=str(doc["_id"]),
        email=doc["email"],
        created_at=doc["created_at"],
        tier=doc.get("tier", "free"),
        subscription_status=doc.get("subscription_status"),
        current_period_end=doc.get("current_period_end"),
    )


def _token_for(doc: dict) -> TokenOut:
    """Builds the {access_token, user} response shared by signup and login."""
    token = create_access_token(str(doc["_id"]), doc.get("token_version", 0))
    return TokenOut(access_token=token, user=_user_out(doc))


@router.post("/signup", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute")
async def signup(request: Request, payload: UserCreate, users_collection=Depends(get_users_collection)):
    # Emails are stored lowercased so "A@x.com" and "a@x.com" are the same
    # account — both here and in every other lookup in this file.
    email = payload.email.lower()
    existing = await users_collection.find_one({"email": email})
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with that email already exists")

    doc = {
        "email": email,
        "password_hash": hash_password(payload.password),
        "token_version": 0,
        "created_at": datetime.now(timezone.utc),
        "tier": "free",
    }
    try:
        result = await users_collection.insert_one(doc)
    except DuplicateKeyError:
        # The find_one check above can't fully close this: two concurrent
        # signups for the same email can both pass it before either inserts.
        # users.email's unique index (see db.py's init_indexes) is what
        # actually prevents the duplicate; this just turns the loser's
        # crash into the same clean 409 the sequential case already gives.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with that email already exists")
    doc["_id"] = result.inserted_id
    # Logs the new user in immediately — no separate "confirm your email
    # then log in" step for this v1.
    return _token_for(doc)


@router.post("/login", response_model=TokenOut)
@limiter.limit("10/minute")
async def login(request: Request, payload: UserLogin, users_collection=Depends(get_users_collection)):
    email = payload.email.lower()
    user = await users_collection.find_one({"email": email})
    # verify_password runs bcrypt even for an unknown email (password_hash
    # None), so response time doesn't reveal which emails are registered.
    password_ok = verify_password(payload.password, user["password_hash"] if user else None)
    if user is None or not password_ok:
        # Same error whether the email doesn't exist or the password is
        # wrong — avoids confirming to an attacker which emails are registered.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    return _token_for(user)


@router.get("/me", response_model=UserOut)
async def me(user: dict = Depends(get_current_user)):
    # Lets the frontend restore a logged-in session on page load: it holds
    # onto the JWT and calls this to fetch the user it belongs to.
    return _user_out(user)


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("5/minute")
async def forgot_password(
    request: Request, payload: ForgotPasswordRequest, users_collection=Depends(get_users_collection)
):
    email = payload.email.lower()
    user = await users_collection.find_one({"email": email})
    if user is not None:
        raw_token, token_hash = generate_reset_token()
        await users_collection.update_one(
            {"_id": user["_id"]},
            {
                "$set": {
                    "reset_token_hash": token_hash,
                    "reset_token_expires": datetime.now(timezone.utc) + timedelta(hours=1),
                }
            },
        )
        reset_url = f"{settings.frontend_url}/reset-password?token={raw_token}"
        try:
            await send_reset_email(email, reset_url)
        except httpx.HTTPError as exc:
            # A Resend outage/misconfiguration (bad key, unverified domain,
            # timeout) shouldn't 500 this endpoint or reveal anything to the
            # caller — the token is already saved, so the user can just
            # request another reset once email is working again. Logged
            # server-side so the failure is still visible to us.
            logger.warning("Failed to send reset email to %s: %s", email, exc)

    # Always return the same response, whether or not the email is registered,
    # so this endpoint can't be used to enumerate accounts.
    return {"detail": "If that email is registered, a reset link has been sent."}


@router.post("/reset-password", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(payload: ResetPasswordRequest, users_collection=Depends(get_users_collection)):
    token_hash = hash_reset_token(payload.token)
    user = await users_collection.find_one({"reset_token_hash": token_hash})
    expires = user.get("reset_token_expires") if user else None
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)  # stored as UTC; older clients read it back naive
    if user is None or expires is None or expires < datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reset link is invalid or has expired")

    # Filtering on the token hash too makes the reset single-use even for
    # two simultaneous requests with the same link: only one can match.
    result = await users_collection.update_one(
        {"_id": user["_id"], "reset_token_hash": token_hash},
        {
            "$set": {"password_hash": hash_password(payload.new_password)},
            # Bumping token_version logs out every device that was using the
            # old password's tokens — important since the password (and thus
            # trust in old sessions) just changed via a possibly-compromised path.
            "$inc": {"token_version": 1},
            # Single-use: the token can't be replayed once consumed.
            "$unset": {"reset_token_hash": "", "reset_token_expires": ""},
        },
    )
    if result is not None and getattr(result, "matched_count", 1) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reset link is invalid or has expired")


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: ChangePasswordRequest,
    user: dict = Depends(get_current_user),
    users_collection=Depends(get_users_collection),
):
    if not verify_password(payload.current_password, user["password_hash"]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")

    await users_collection.update_one(
        {"_id": user["_id"]},
        # Same token_version bump as reset-password, for the same reason —
        # this also means the token used to make *this* request stops
        # working right after, so the frontend signs back in with the new
        # password (see Account.jsx). Any pending reset link is cancelled
        # too: it was issued for the old password.
        {
            "$set": {"password_hash": hash_password(payload.new_password)},
            "$inc": {"token_version": 1},
            "$unset": {"reset_token_hash": "", "reset_token_expires": ""},
        },
    )
