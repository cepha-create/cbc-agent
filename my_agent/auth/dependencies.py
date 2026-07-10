from fastapi import Header, Depends, HTTPException
from my_agent.auth.supabase_client import SUPABASE_URL, SUPABASE_KEY
from my_agent.http_client import get_http_client


# FIX #12: replaced `async with httpx.AsyncClient()` (new client per request)
# with the module-level shared client initialized in lifespan. Same behavior,
# no per-request connection overhead.

async def get_current_user(authorization: str = Header(...)):
    token = authorization.removeprefix("Bearer ").strip()
    try:
        client = get_http_client()
        res = await client.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={
                "Authorization": f"Bearer {token}",
                "apikey": SUPABASE_KEY,
            },
        )
        if res.status_code != 200:
            raise ValueError("Non-200 response")
        user_data = res.json()
        if not user_data.get("id"):
            raise ValueError("No user returned")
        return user_data
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired token")


async def get_active_session(
    user=Depends(get_current_user),
    x_device_id: str = Header(...),
):
    rows = await _ensure_session_row_for_device(user["id"], x_device_id)
    if not rows:
        raise HTTPException(
            status_code=401, detail="Device not authorized or session revoked"
        )
    return rows[0]


async def _ensure_session_row_for_device(user_id: str, device_id: str) -> list:
    client = get_http_client()

    # Step 1: Check if active session exists
    res = await client.get(
        f"{SUPABASE_URL}/rest/v1/sessions",
        params={
            "user_id": f"eq.{user_id}",
            "device_id": f"eq.{device_id}",
            "revoked": "eq.false",
            "select": "*",
            "limit": "1",
        },
        headers={
            "apikey": SUPABASE_KEY,
            "Authorization": f"Bearer {SUPABASE_KEY}",
        },
    )
    if res.status_code != 200:
        return []

    rows = res.json()
    if rows:
        return rows

    # Step 2: No active session. Check if it was explicitly revoked (not transient).
    # If a revoked row exists for this device, it means another device logged in
    # and revoked this one. Don't recover — sync with frontend logout.
    check_revoked = await client.get(
        f"{SUPABASE_URL}/rest/v1/sessions",
        params={
            "user_id": f"eq.{user_id}",
            "device_id": f"eq.{device_id}",
            "revoked": "eq.true",
            "select": "id",
            "limit": "1",
        },
        headers={
            "apikey": SUPABASE_KEY,
            "Authorization": f"Bearer {SUPABASE_KEY}",
        },
    )
    if check_revoked.status_code == 200 and check_revoked.json():
        # Device was explicitly revoked. Return empty to trigger 401.
        return []

    # Step 3: No active or revoked row. Transient miss — create one.
    create_res = await client.post(
        f"{SUPABASE_URL}/rest/v1/sessions",
        json={"user_id": user_id, "device_id": device_id, "revoked": False},
        headers={
            "apikey": SUPABASE_KEY,
            "Authorization": f"Bearer {SUPABASE_KEY}",
            "Content-Type": "application/json",
        },
    )

    if create_res.status_code not in (200, 201, 204):
        return []

    res = await client.get(
        f"{SUPABASE_URL}/rest/v1/sessions",
        params={
            "user_id": f"eq.{user_id}",
            "device_id": f"eq.{device_id}",
            "revoked": "eq.false",
            "select": "*",
            "limit": "1",
        },
        headers={
            "apikey": SUPABASE_KEY,
            "Authorization": f"Bearer {SUPABASE_KEY}",
        },
    )
    if res.status_code != 200:
        return []
    return res.json()