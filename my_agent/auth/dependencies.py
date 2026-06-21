import httpx
from fastapi import Header, Depends, HTTPException
from my_agent.auth.supabase_client import SUPABASE_URL, SUPABASE_KEY

# Use httpx for ALL Supabase calls — no sync postgrest client in async paths


async def get_current_user(authorization: str = Header(...)):
    token = authorization.removeprefix("Bearer ").strip()
    try:
        async with httpx.AsyncClient() as client:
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
    # FIX: use async httpx instead of the sync supabase postgrest client
    async with httpx.AsyncClient() as client:
        res = await client.get(
            f"{SUPABASE_URL}/rest/v1/sessions",
            params={
                "user_id": f"eq.{user['id']}",
                "device_id": f"eq.{x_device_id}",
                "revoked": "eq.false",
                "select": "*",
                "limit": "1",
            },
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {SUPABASE_KEY}",  # service role key for REST API
            },
        )
    if res.status_code != 200 or not res.json():
        raise HTTPException(
            status_code=401, detail="Device not authorized or session revoked"
        )
    return res.json()[0]