from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from my_agent.auth.dependencies import get_active_session
from my_agent.subscription.mpesa_service import (
    get_or_create_subscription,
    initiate_stk_push,
    process_callback,
    get_payment_status,
)

router = APIRouter(prefix="/api/v1/subscription")


class InitiatePaymentRequest(BaseModel):
    phone: str


# ── GET /api/v1/subscription ──────────────────────────────────────────────────
@router.get("")
async def get_subscription(session: dict = Depends(get_active_session)):
    """Returns the current user's subscription status."""
    user_id = session["user_id"]
    sub = await get_or_create_subscription(user_id)
    return {
        "status":          sub["status"],
        "questions_used":  sub["questions_used"],
        "questions_limit": 5,
        "paid_at":         sub.get("paid_at"),
        "expires_at":      sub.get("expires_at"),
    }


# ── GET /api/v1/subscription/poll ─────────────────────────────────────────────
@router.get("/poll")
async def poll_payment_status(session: dict = Depends(get_active_session)):
    """Lightweight poll endpoint — frontend calls this every 3s after STK push."""
    user_id = session["user_id"]
    return await get_payment_status(user_id)


# ── POST /api/v1/subscription/initiate ───────────────────────────────────────
@router.post("/initiate")
async def initiate_payment(
    data: InitiatePaymentRequest,
    session: dict = Depends(get_active_session),
):
    """Validates phone, checks active subscription, triggers STK push."""
    user_id = session["user_id"]
    try:
        result = await initiate_stk_push(user_id, data.phone)
        return {
            "message":             "STK push sent. Check your phone to complete payment.",
            "checkout_request_id": result.get("CheckoutRequestID"),
        }
    except ValueError as e:
        if str(e) == "active_subscription":
            raise HTTPException(
                status_code=409,
                detail="You already have an active subscription. Come back when it expires.",
            )
        # Phone validation error
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"M-Pesa error: {str(e)}")


# ── POST /api/v1/subscription/callback ───────────────────────────────────────
# Public endpoint — no auth, Daraja calls this directly
@router.post("/callback")
async def mpesa_callback(request: Request):
    """Receives M-Pesa payment confirmation from Daraja."""
    body = await request.json()
    print("📲 M-Pesa callback received:", body)
    try:
        await process_callback(body)
    except Exception as e:
        print(f"⚠️ Callback processing error: {e}")
    # Always return 200 — Daraja retries indefinitely on non-200
    return {"ResultCode": 0, "ResultDesc": "Accepted"}
