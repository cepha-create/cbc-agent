import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel
from my_agent.auth.supabase_client import supabase, SUPABASE_URL, SUPABASE_KEY
from my_agent.subscription.mpesa_service import get_or_create_subscription
from my_agent.limiter import limiter

router = APIRouter(prefix="/api/v1/auth")


class AuthRequest(BaseModel):
    email: str
    password: str
    device_id: str


class RefreshRequest(BaseModel):
    refresh_token: str
    device_id: str


# ---------------------------------------------------------------------------
# REGISTER
# Rate limited: 3 attempts per minute per IP.
# ---------------------------------------------------------------------------
@router.post("/register")
@limiter.limit("3/minute")
async def register(request: Request, data: AuthRequest):
    res = supabase.auth.sign_up({"email": data.email, "password": data.password})
    if not res.user:
        raise HTTPException(status_code=400, detail="Registration failed")

    user_id = res.user.id

    if res.session is None:
        return {"message": "Registration successful. Please confirm your email before logging in."}

    supabase.table("sessions").update({"revoked": True}) \
        .eq("user_id", user_id).eq("device_id", data.device_id).execute()
    supabase.table("sessions").insert(
        {"user_id": user_id, "device_id": data.device_id}
    ).execute()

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
# LOGIN
# Rate limited: 5 attempts per minute per IP.
# ---------------------------------------------------------------------------
@router.post("/login")
@limiter.limit("5/minute")
def login(request: Request, data: AuthRequest):
    try:
        auth_res = supabase.auth.sign_in_with_password(
            {"email": data.email, "password": data.password}
        )
        if auth_res.user is None or auth_res.session is None:
            raise ValueError("No user/session returned")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    user_id = auth_res.user.id

    supabase.table("sessions").update({"revoked": True}) \
        .eq("user_id", user_id).eq("revoked", False).execute()
    supabase.table("sessions").insert(
        {"user_id": user_id, "device_id": data.device_id}
    ).execute()

    return {
        "access_token": auth_res.session.access_token,
        "refresh_token": auth_res.session.refresh_token,
        "expires_at": getattr(auth_res.session, "expires_at", None),
        "expires_in": getattr(auth_res.session, "expires_in", None),
        "user_id": user_id,
    }


# ---------------------------------------------------------------------------
# LOGOUT — unchanged
# ---------------------------------------------------------------------------
@router.post("/logout")
async def logout(authorization: str = Header(...), x_device_id: str = Header(...)):
    token = authorization.removeprefix("Bearer ").strip()

    async with httpx.AsyncClient() as client:
        user_res = await client.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={
                "Authorization": f"Bearer {token}",
                "apikey": SUPABASE_KEY,
            },
        )
        if user_res.status_code != 200:
            raise HTTPException(status_code=401, detail="Invalid token")
        user_data = user_res.json()
        if not user_data.get("id"):
            raise HTTPException(status_code=401, detail="Invalid token")

        supabase.table("sessions") \
            .update({"revoked": True}) \
            .eq("user_id", user_data["id"]) \
            .eq("device_id", x_device_id) \
            .execute()

        try:
            await client.post(
                f"{SUPABASE_URL}/auth/v1/logout",
                headers={
                    "Authorization": f"Bearer {token}",
                    "apikey": SUPABASE_KEY,
                },
            )
        except Exception:
            pass

    return {"message": "Logged out"}


# ---------------------------------------------------------------------------
# REFRESH — unchanged
# ---------------------------------------------------------------------------
@router.post("/refresh")
async def refresh(data: RefreshRequest):
    try:
        async with httpx.AsyncClient() as client:
            res = await client.post(
                f"{SUPABASE_URL}/auth/v1/token?grant_type=refresh_token",
                json={"refresh_token": data.refresh_token},
                headers={
                    "apikey": SUPABASE_KEY,
                    "Content-Type": "application/json",
                },
            )
        if res.status_code != 200:
            raise ValueError("Non-200 response")
        session_data = res.json()
        if not session_data.get("access_token"):
            raise ValueError("No session returned")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    user_id = session_data["user"]["id"]

    row = supabase.table("sessions") \
        .select("id") \
        .eq("user_id", user_id) \
        .eq("device_id", data.device_id) \
        .eq("revoked", False) \
        .execute()

    if not row.data:
        raise HTTPException(status_code=401, detail="Device not authorized or session revoked")

    return {
        "access_token": session_data["access_token"],
        "refresh_token": session_data["refresh_token"],
        "expires_at": session_data.get("expires_at"),
        "expires_in": session_data.get("expires_in"),
    }


# ---------------------------------------------------------------------------
# ME — unchanged
# ---------------------------------------------------------------------------
@router.get("/me")
async def me(authorization: str = Header(...), x_device_id: str = Header(...)):
    token = authorization.removeprefix("Bearer ").strip()

    async with httpx.AsyncClient() as client:
        res = await client.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={
                "Authorization": f"Bearer {token}",
                "apikey": SUPABASE_KEY,
            },
        )
    if res.status_code != 200:
        raise HTTPException(status_code=401, detail="Invalid token")
    user_data = res.json()
    if not user_data.get("id"):
        raise HTTPException(status_code=401, detail="Invalid token")

    row = supabase.table("sessions") \
        .select("*") \
        .eq("user_id", user_data["id"]) \
        .eq("device_id", x_device_id) \
        .eq("revoked", False) \
        .execute()

    if not row.data:
        raise HTTPException(status_code=401, detail="Device not authorized or session revoked")

    return {
        "user_id": user_data["id"],
        "email": user_data["email"],
        "device_id": x_device_id,
    }
