import re
import httpx
from datetime import datetime, timezone, timedelta
from my_agent.config import settings
import my_agent.auth.supabase_client as _sb_module
from dateutil import parser as dateutil_parser


def _db():
    """
    Returns the async Supabase client.
    Raises clearly if init_async_client() wasn't called during app startup.
    """
    client = _sb_module.async_supabase
    if client is None:
        raise RuntimeError(
            "async_supabase is None — make sure init_async_client() "
            "is called inside the FastAPI lifespan before any requests."
        )
    return client


# ── Phone validation ──────────────────────────────────────────────────────────

def _validate_phone(phone: str) -> None:
    """Raises ValueError if phone is not a valid Kenyan number."""
    cleaned = phone.strip().replace(" ", "")
    if not re.match(r'^(07|01)\d{8}$', cleaned):
        raise ValueError("Invalid phone number. Use format 07XXXXXXXX or 01XXXXXXXX.")


def _format_phone(phone: str) -> str:
    """Convert 07XXXXXXXX to 2547XXXXXXXX (IntaSend accepts both, but E.164 is safer)."""
    phone = phone.strip().replace(" ", "")
    if phone.startswith("0"):
        return "254" + phone[1:]
    if phone.startswith("+"):
        return phone[1:]
    return phone


# ── Subscription DB helpers ───────────────────────────────────────────────────

async def get_or_create_subscription(user_id: str) -> dict:
    """Returns the user's subscription row, creating it if it doesn't exist."""
    res = await _db().table("subscriptions").select("*").eq("user_id", user_id).execute()
    if res.data:
        return res.data[0]
    insert = await _db().table("subscriptions").insert({
        "user_id":        user_id,
        "status":         "free",
        "questions_used": 0,
    }).execute()
    return insert.data[0]


async def check_and_enforce_limit(user_id: str) -> dict:
    """
    Returns subscription info. Raises ValueError if free-tier limit exceeded.
    Lazily expires paid subscriptions past their expiry date.
    """
    sub = await get_or_create_subscription(user_id)

    # Lazy expiry — downgrade to free if paid tier has expired
    if sub["status"] == "paid" and sub.get("expires_at"):
        expires_at = dateutil_parser.isoparse(sub["expires_at"])
        if datetime.now(timezone.utc) > expires_at:
            await _db().table("subscriptions").update({
                "status": "free",
            }).eq("user_id", user_id).execute()
            sub["status"] = "free"

    # Free tier limit
    if sub["status"] == "free" and sub["questions_used"] >= 5:
        raise ValueError("free_limit_reached")

    return sub


async def increment_question_count(user_id: str) -> None:
    """
    Atomically increments questions_used for free-tier users only.
    Uses a Postgres function to avoid race conditions.
    """
    await _db().rpc("increment_questions_used", {"p_user_id": user_id}).execute()


async def get_payment_status(user_id: str) -> dict:
    """
    Called by the frontend to poll payment status after STK push.
    Returns current subscription status so the UI can update without a full refresh.
    """
    sub = await get_or_create_subscription(user_id)
    return {
        "status":         sub["status"],
        "questions_used": sub["questions_used"],
        "expires_at":     sub.get("expires_at"),
    }


# ── Payment logging ───────────────────────────────────────────────────────────

async def _log_payment(
    checkout_request_id: str | None,
    result_code: int,
    result_desc: str,
    mpesa_receipt: str | None = None,
    phone: str | None = None,
    amount: int | None = None,
    user_id: str | None = None,
    raw_callback: dict | None = None,
) -> None:
    """Logs every payment callback to the payment_logs table."""
    try:
        await _db().table("payment_logs").insert({
            "checkout_request_id": checkout_request_id,
            "result_code":         result_code,
            "result_desc":         result_desc,
            "mpesa_receipt":       mpesa_receipt,
            "phone":               phone,
            "amount":              amount,
            "user_id":             user_id,
            "raw_callback":        raw_callback,
        }).execute()
    except Exception as e:
        print(f"⚠️ Failed to log payment event: {e}")


# ── STK Push via IntaSend ─────────────────────────────────────────────────────

async def initiate_stk_push(user_id: str, phone: str) -> dict:
    """
    Validates phone, checks for active subscription,
    then triggers an M-Pesa STK push through IntaSend.

    IntaSend docs: https://developers.intasend.com/reference/mpesa-stk-push
    Sign up free at: https://sandbox.intasend.com/account/register/

    Required settings (add to your .env / config):
        INTASEND_API_KEY       — Secret key from IntaSend dashboard
        INTASEND_BASE_URL      — https://sandbox.intasend.com  (test)
                                 https://api.intasend.com       (live)
        INTASEND_CALLBACK_URL  — Your public /api/v1/subscription/callback URL
        MPESA_AMOUNT           — Amount in KES (reused from existing config)
    """
    # Block if user already has an active paid subscription
    sub = await get_or_create_subscription(user_id)
    if sub["status"] == "paid" and sub.get("expires_at"):
        expires_at = dateutil_parser.isoparse(sub["expires_at"])
        if datetime.now(timezone.utc) < expires_at:
            raise ValueError("active_subscription")

    # Validate phone before making any network call
    _validate_phone(phone)
    msisdn = _format_phone(phone)

    payload = {
        "phone_number": msisdn,
        "amount":       settings.MPESA_AMOUNT,
        "currency":     "KES",
        "api_ref":      f"user-{user_id}",          # visible in IntaSend dashboard
        "comment":      "MwalimuMkononi 28-day subscription",
        "webhook_url":  settings.INTASEND_CALLBACK_URL,
    }

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{settings.INTASEND_BASE_URL}/api/v1/payment/mpesa-stk-push/",
            json=payload,
            headers={
                "Authorization":  f"Bearer {settings.INTASEND_API_KEY}",
                "Content-Type":   "application/json",
            },
            timeout=15,
        )
        print(f"🔍 IntaSend response: {resp.status_code} {resp.text}")  # ADD THIS LINE
        resp.raise_for_status()
        data = resp.json()

    # IntaSend returns { "invoice": { "invoice_id": "...", "state": "PENDING", ... } }
    invoice_id = data.get("invoice", {}).get("invoice_id")

    # Store invoice_id as the pending checkout reference
    await _db().table("subscriptions").update({
        "phone":               phone,
        "pending_checkout_id": invoice_id,
    }).eq("user_id", user_id).execute()

    print(f"✅ STK push initiated for user {user_id}, invoice: {invoice_id}")

    # Return a shape consistent with the router's expectation:
    # router reads result.get("CheckoutRequestID") — map invoice_id there
    return {
        "CheckoutRequestID": invoice_id,
        **data,
    }


# ── Callback handler ──────────────────────────────────────────────────────────

async def process_callback(body: dict) -> None:
    """
    Called by IntaSend after payment completes or fails.

    IntaSend webhook payload shape:
    {
        "invoice": {
            "invoice_id":       "...",
            "state":            "COMPLETE" | "FAILED" | "PENDING",
            "mpesa_reference":  "ABC123XYZ",   # M-Pesa receipt number
            "value":            "100.00",
            "account":          "254712345678",
            "api_ref":          "user-<user_id>"
        },
        "challenge": "<your_challenge_string>"   # optional HMAC verification
    }

    We match on pending_checkout_id = invoice_id, same as Daraja's CheckoutRequestID.
    """
    # IntaSend's real webhook payload is flat — no nested "invoice" key.
    # The nested shape only appears in the STK-push initiation API response.
    invoice     = body.get("invoice", body)
    invoice_id  = invoice.get("invoice_id")
    state       = (invoice.get("state") or "").upper()      # COMPLETE | FAILED | PENDING
    receipt     = invoice.get("mpesa_reference")
    amount_raw  = invoice.get("value")
    phone       = invoice.get("account")

    # Map IntaSend states to a numeric result_code (0 = success, 1 = failure)
    result_code = 0 if state == "COMPLETE" else 1
    result_desc = state

    # Find the subscription row by pending_checkout_id
    res = await _db().table("subscriptions") \
        .select("*") \
        .eq("pending_checkout_id", invoice_id) \
        .execute()

    user_id = res.data[0]["user_id"] if res.data else None

    # Log every callback regardless of outcome
    await _log_payment(
        checkout_request_id=invoice_id,
        result_code=result_code,
        result_desc=result_desc,
        mpesa_receipt=receipt,
        phone=str(phone) if phone else None,
        amount=int(float(amount_raw)) if amount_raw else None,
        user_id=user_id,
        raw_callback=body,
    )

    if state != "COMPLETE":
        print(f"⚠️ Payment not completed for invoice {invoice_id}: {state}")
        return

    if not res.data:
        print(f"⚠️ No subscription found for pending invoice ID: {invoice_id}")
        return

    sub = res.data[0]

    # Duplicate callback protection — already activated with same receipt
    if sub["status"] == "paid" and sub.get("mpesa_receipt") == receipt:
        print(f"ℹ️ Duplicate callback ignored for invoice {invoice_id}")
        return

    # Activate subscription for 28 days
    now        = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=28)

    await _db().table("subscriptions").update({
        "status":               "paid",
        "paid_at":              now.isoformat(),
        "expires_at":           expires_at.isoformat(),
        "mpesa_receipt":        receipt,
        "pending_checkout_id":  None,       # clear pending after confirmation
        "questions_used":       0,          # reset on upgrade/renewal
    }).eq("pending_checkout_id", invoice_id).execute()

    print(f"✅ Subscription activated for user {user_id}, expires {expires_at.date()}")
