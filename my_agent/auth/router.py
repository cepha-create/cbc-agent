import asyncio
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel
from my_agent.auth.supabase_client import (
    supabase_auth,
    supabase_admin,
    SUPABASE_URL,
    SUPABASE_KEY,
)
from my_agent.subscription.mpesa_service import get_or_create_subscription
from my_agent.http_client import get_http_client
from my_agent.limiter import limiter
import time
from datetime import datetime

router = APIRouter(prefix="/api/v1/auth")


class AuthRequest(BaseModel):
    email: str
    password: str
    device_id: str
    referral_code: str | None = None


class RefreshRequest(BaseModel):
    refresh_token: str
    device_id: str


class ForgotPasswordRequest(BaseModel):
    email: str
    redirect_to: str


class ResetPasswordRequest(BaseModel):
    access_token: str
    new_password: str


class ResendVerificationRequest(BaseModel):
    email: str


# ---------------------------------------------------------------------------
# FIX: all `sessions` table operations below were previously implemented with
# the SYNC supabase-py client (`supabase_auth` / `supabase_admin`), wrapped in
# asyncio.to_thread. That sync client wraps a single shared connection/session
# object created once at module load, which is not safe for concurrent use
# across multiple threads. Once /me started being called more frequently
# (on-mount validation + polling), concurrent requests began colliding on
# that shared sync client, causing spurious empty results even when the
# underlying row was correctly `revoked: false` — surfacing as sporadic
# "Device not authorized or session revoked" 401s on valid sessions.
#
# Fix: talk to Supabase's REST endpoint directly via the shared ASYNC httpx
# client (same pattern already used correctly in auth/dependencies.py's
# get_active_session), which handles concurrent requests safely.
# ---------------------------------------------------------------------------

REST_SESSIONS_URL = f"{SUPABASE_URL}/rest/v1/sessions"


def _admin_headers() -> dict:
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
    }


async def _revoke_sessions(user_id: str) -> None:
    client = get_http_client()
    await client.patch(
        REST_SESSIONS_URL,
        params={
            "user_id": f"eq.{user_id}",
            "revoked": "eq.false",
        },
        json={"revoked": True},
        headers=_admin_headers(),
    )


async def _insert_session(user_id: str, device_id: str) -> None:
    client = get_http_client()
    await client.post(
        REST_SESSIONS_URL,
        json={"user_id": user_id, "device_id": device_id, "revoked": False},
        headers=_admin_headers(),
    )


async def _revoke_device_session(user_id: str, device_id: str) -> None:
    client = get_http_client()
    await client.patch(
        REST_SESSIONS_URL,
        params={
            "user_id": f"eq.{user_id}",
            "device_id": f"eq.{device_id}",
        },
        json={"revoked": True},
        headers=_admin_headers(),
    )


async def _get_active_session_row(user_id: str, device_id: str) -> list:
    client = get_http_client()
    res = await client.get(
        REST_SESSIONS_URL,
        params={
            "user_id": f"eq.{user_id}",
            "device_id": f"eq.{device_id}",
            "revoked": "eq.false",
            "select": "id",
        },
        headers=_admin_headers(),
    )
    if res.status_code != 200:
        return []
    return res.json()


async def _get_me_session_row(user_id: str, device_id: str) -> list:
    client = get_http_client()
    res = await client.get(
        REST_SESSIONS_URL,
        params={
            "user_id": f"eq.{user_id}",
            "device_id": f"eq.{device_id}",
            "revoked": "eq.false",
            "select": "*",
        },
        headers=_admin_headers(),
    )
    if res.status_code != 200:
        return []
    return res.json()


async def _ensure_session_row(user_id: str, device_id: str) -> list:
    client = get_http_client()

    row = await _get_active_session_row(user_id, device_id)
    if row:
        return row

    res = await client.post(
        REST_SESSIONS_URL,
        json={"user_id": user_id, "device_id": device_id, "revoked": False},
        headers=_admin_headers(),
    )

    if res.status_code not in (200, 201, 204):
        return []

    return await _get_active_session_row(user_id, device_id)


# ---------------------------------------------------------------------------
# NEW: used by refresh() to check session validity BEFORE the Supabase token
# exchange happens. We don't have user_id yet at that point (it previously
# only came from Supabase's response), so this looks up the active session
# row by device_id alone. Under the single-device-per-user model, a device
# should have at most one active (revoked=false) row at any time, so this is
# a safe lookup key on its own — no user_id needed yet.
# ---------------------------------------------------------------------------
async def _get_active_session_by_device(device_id: str) -> list:
    client = get_http_client()
    res = await client.get(
        REST_SESSIONS_URL,
        params={
            "device_id": f"eq.{device_id}",
            "revoked": "eq.false",
            "select": "id,user_id",
        },
        headers=_admin_headers(),
    )
    if res.status_code != 200:
        return []
    return res.json()


# ---------------------------------------------------------------------------
# REGISTER — rate limited: 3 attempts per minute per IP
# ---------------------------------------------------------------------------
@router.post("/register")
@limiter.limit("3/minute")
async def register(request: Request, data: AuthRequest):
    try:
        res = await asyncio.to_thread(
            supabase_auth.auth.sign_up,
            {"email": data.email, "password": data.password},
        )
    except Exception as e:
        message = str(e)

        # Supabase signup rate limit
        if "For security purposes" in message:
            raise HTTPException(status_code=429, detail=message)

        raise HTTPException(status_code=500, detail="Registration failed")

    if not res.user:
        raise HTTPException(status_code=400, detail="Registration failed")

    user_id = res.user.id

    if data.referral_code:
        await _attach_referral(user_id, data.referral_code)

    if res.session is None:
        return {
            "message": "Registration successful. Please confirm your email before logging in."
        }

    # Single-device-per-user: revoke any existing active session, insert new one
    await _revoke_sessions(user_id)
    await _insert_session(user_id, data.device_id)

    # Create free subscription row
    await get_or_create_subscription(user_id)

    return {
        "message": "Registration successful",
        "access_token": res.session.access_token,
        "refresh_token": res.session.refresh_token,
        "expires_at": getattr(res.session, "expires_at", None),
        "expires_in": getattr(res.session, "expires_in", None),
        "user_id": user_id,
    }


# ---------------------------------------------------------------------------
# LOGIN — rate limited: 5 attempts per minute per IP
# ---------------------------------------------------------------------------
@router.post("/login")
@limiter.limit("5/minute")
async def login(request: Request, data: AuthRequest):
    try:
        auth_res = await asyncio.to_thread(
            supabase_auth.auth.sign_in_with_password,
            {"email": data.email, "password": data.password},
        )
        if auth_res.user is None or auth_res.session is None:
            raise ValueError("No user/session returned")
    except Exception as e:
        # FIX: previously every login failure — wrong password AND an
        # unverified email — was collapsed into the same generic
        # "Invalid email or password" message. Users who hadn't confirmed
        # their email had no way to know that was the actual problem, and
        # assumed their password was wrong. Supabase's auth error for this
        # case includes "email_not_confirmed" / "Email not confirmed" in
        # its message, so detect that specifically and return a distinct,
        # actionable error instead.
        msg = str(e).lower()
        if "email_not_confirmed" in msg or "email not confirmed" in msg:
            raise HTTPException(status_code=403, detail="email_not_confirmed")
        raise HTTPException(status_code=401, detail="Invalid email or password")

    user_id = auth_res.user.id

    # Single-device-per-user: revoke all active sessions, insert new one
    await _revoke_sessions(user_id)
    await _insert_session(user_id, data.device_id)

    return {
        "access_token": auth_res.session.access_token,
        "refresh_token": auth_res.session.refresh_token,
        "expires_at": getattr(auth_res.session, "expires_at", None),
        "expires_in": getattr(auth_res.session, "expires_in", None),
        "user_id": user_id,
    }


# ---------------------------------------------------------------------------
# LOGOUT
# ---------------------------------------------------------------------------
@router.post("/logout")
async def logout(authorization: str = Header(...), x_device_id: str = Header(...)):
    token = authorization.removeprefix("Bearer ").strip()
    client = get_http_client()

    user_res = await client.get(
        f"{SUPABASE_URL}/auth/v1/user",
        headers={"Authorization": f"Bearer {token}", "apikey": SUPABASE_KEY},
    )
    if user_res.status_code != 200:
        raise HTTPException(status_code=401, detail="Invalid token")
    user_data = user_res.json()
    if not user_data.get("id"):
        raise HTTPException(status_code=401, detail="Invalid token")

    await _revoke_device_session(user_data["id"], x_device_id)

    try:
        await client.post(
            f"{SUPABASE_URL}/auth/v1/logout",
            headers={"Authorization": f"Bearer {token}", "apikey": SUPABASE_KEY},
        )
    except Exception:
        pass

    return {"message": "Logged out"}


# ---------------------------------------------------------------------------
# REFRESH — session-first: session-row check → then Supabase exchange
#
# CHANGED (Option A fix for the refresh_token_already_used stranding bug):
# Previously this called Supabase's token exchange FIRST, then checked the
# session row SECOND. That meant a legitimately-active device could have its
# refresh token successfully rotated by Supabase, then get rejected by the
# session-row check afterward — and since the response was a 401, the new
# token pair was never sent back to the frontend. The frontend kept the OLD
# (now Supabase-dead) refresh token in localStorage, and the next refresh
# attempt with that same dead token correctly got "refresh_token_already_used"
# from Supabase — with no frontend race or duplicate request involved at all.
#
# Fix: check the session row BEFORE touching Supabase. If the device isn't
# authorized, reject immediately — Supabase's token is never consumed, so
# nothing can be stranded. After a successful Supabase exchange, we also
# cross-check that the row's user_id matches the user_id Supabase returned,
# as an integrity safety net (should always match under normal operation).
# ---------------------------------------------------------------------------


@router.post("/refresh")
async def refresh(data: RefreshRequest):
    client = get_http_client()

    token_tail = data.refresh_token[-8:] if data.refresh_token else "MISSING"
    start = time.monotonic()
    print(f"[REFRESH] START token=...{token_tail} device={data.device_id} time={datetime.utcnow().isoformat()}")

    # Step 1: session-row check FIRST, before Supabase is ever touched.
    session_rows = await _get_active_session_by_device(data.device_id)
    if not session_rows:
        print(f"[REFRESH] REJECTED pre-exchange, no active session row device={data.device_id}")
        raise HTTPException(status_code=401, detail="Device not authorized or session revoked")

    expected_user_id = session_rows[0]["user_id"]

    # Step 2: only now exchange the refresh token with Supabase.
    try:
        res = await client.post(
            f"{SUPABASE_URL}/auth/v1/token?grant_type=refresh_token",
            json={"refresh_token": data.refresh_token},
            headers={"apikey": SUPABASE_KEY, "Content-Type": "application/json"},
        )

        elapsed = time.monotonic() - start
        print(f"[REFRESH] Supabase responded status={res.status_code} elapsed={elapsed:.2f}s token=...{token_tail}")

        if res.status_code != 200:
            try:
                body = res.json()
            except Exception:
                body = {}

            print(f"[REFRESH] FAILURE body={body} token=...{token_tail} device={data.device_id}")

            if (
                res.status_code == 400
                and (
                    body.get("error_code") == "refresh_token_already_used"
                    or "refresh_token_already_used" in str(body).lower()
                )
            ):
                print(f"[REFRESH] REJECTED as already-used token=...{token_tail} device={data.device_id}")
                raise HTTPException(status_code=409, detail="refresh_token_already_used")

            raise ValueError(f"Supabase returned {res.status_code}: {res.text}")

        session_data = res.json()
        user_id = session_data.get("user", {}).get("id")
        if not session_data.get("access_token") or not user_id:
            raise ValueError("Incomplete response from Supabase")

        new_token_tail = session_data.get("refresh_token", "")[-8:]
        print(f"[REFRESH] SUCCESS old_token=...{token_tail} new_token=...{new_token_tail} user={user_id} device={data.device_id}")

    except HTTPException:
        raise
    except Exception as e:
        print(f"[REFRESH] EXCEPTION token=...{token_tail} device={data.device_id} error={e}")
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    # Step 3: integrity check — the user Supabase just authenticated should
    # match the user_id on the session row we validated in Step 1. A mismatch
    # would mean the device_id's active session belongs to someone else,
    # which should never happen under normal operation but is worth guarding.
    if user_id != expected_user_id:
        print(f"[REFRESH] USER MISMATCH expected={expected_user_id} got={user_id} device={data.device_id}")
        raise HTTPException(status_code=401, detail="Device not authorized or session revoked")

    return {
        "access_token": session_data["access_token"],
        "refresh_token": session_data["refresh_token"],
        "expires_at": session_data.get("expires_at"),
        "expires_in": session_data.get("expires_in"),
    }


# ---------------------------------------------------------------------------
# ME
# ---------------------------------------------------------------------------
@router.get("/me")
async def me(authorization: str = Header(...), x_device_id: str = Header(...)):
    token = authorization.removeprefix("Bearer ").strip()
    client = get_http_client()

    res = await client.get(
        f"{SUPABASE_URL}/auth/v1/user",
        headers={"Authorization": f"Bearer {token}", "apikey": SUPABASE_KEY},
    )
    if res.status_code != 200:
        raise HTTPException(status_code=401, detail="Invalid token")
    user_data = res.json()
    if not user_data.get("id"):
        raise HTTPException(status_code=401, detail="Invalid token")

    row = await _get_active_session_row(user_data["id"], x_device_id)
    if not row:
        raise HTTPException(status_code=401, detail="Device not authorized or session revoked")

    return {
        "user_id":   user_data["id"],
        "email":     user_data["email"],
        "device_id": x_device_id,
    }


# ---------------------------------------------------------------------------
# RESEND VERIFICATION — rate limited: 3 attempts per minute per IP
# ---------------------------------------------------------------------------
@router.post("/resend-verification")
@limiter.limit("3/minute")
async def resend_verification(request: Request, data: ResendVerificationRequest):
    client = get_http_client()
    await client.post(
        f"{SUPABASE_URL}/auth/v1/resend",
        json={"type": "signup", "email": data.email},
        headers={"apikey": SUPABASE_KEY, "Content-Type": "application/json"},
    )
    # Always return the same generic message regardless of whether the
    # email exists/is already confirmed — avoids leaking account existence.
    return {"message": "If that email needs verification, a new link has been sent."}


# ---------------------------------------------------------------------------
# FORGOT PASSWORD
# ---------------------------------------------------------------------------
@router.post("/forgot-password")
async def forgot_password(data: ForgotPasswordRequest):
    client = get_http_client()
    await client.post(
        f"{SUPABASE_URL}/auth/v1/recover",
        json={"email": data.email},
        params={"redirect_to": data.redirect_to},
        headers={"apikey": SUPABASE_KEY, "Content-Type": "application/json"},
    )
    return {"message": "If that email is registered, a reset link has been sent."}


# ---------------------------------------------------------------------------
# RESET PASSWORD
# ---------------------------------------------------------------------------
@router.post("/reset-password")
async def reset_password(data: ResetPasswordRequest):
    client = get_http_client()
    res = await client.put(
        f"{SUPABASE_URL}/auth/v1/user",
        json={"password": data.new_password},
        headers={
            "Authorization": f"Bearer {data.access_token}",
            "apikey": SUPABASE_KEY,
            "Content-Type": "application/json",
        },
    )
    if res.status_code != 200:
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")
    return {"message": "Password updated successfully"}

async def _attach_referral(user_id: str, referral_code: str) -> None:
    client = get_http_client()
    normalized_code = referral_code.strip().upper()
    res = await client.get(
        f"{SUPABASE_URL}/rest/v1/referrers",
        params={
            "referral_code": f"eq.{normalized_code}",
            "active": "eq.true",
            "select": "id",
        },
        headers=_admin_headers(),
    )
    rows = res.json() if res.status_code == 200 else []
    if not rows:
        return

    referrer_id = rows[0]["id"]
    try:
        await client.post(
            f"{SUPABASE_URL}/rest/v1/referrals",
            json={"user_id": user_id, "referrer_id": referrer_id},
            headers=_admin_headers(),
        )
    except Exception:
        pass