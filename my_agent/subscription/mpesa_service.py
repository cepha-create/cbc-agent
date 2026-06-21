import base64
import re
import httpx
from datetime import datetime, timezone, timedelta
from my_agent.config import settings
from my_agent.auth.supabase_client import supabase


# ── Phone validation ──────────────────────────────────────────────────────────

def _validate_phone(phone: str) -> None:
    """Raises ValueError if phone is not a valid Kenyan number."""
    cleaned = phone.strip().replace(" ", "")
    if not re.match(r'^(07|01)\d{8}$', cleaned):
        raise ValueError("Invalid phone number. Use format 07XXXXXXXX or 01XXXXXXXX.")


def _format_phone(phone: str) -> str:
    """Convert 07XXXXXXXX to 2547XXXXXXXX."""
    phone = phone.strip().replace(" ", "")
    if phone.startswith("0"):
        return "254" + phone[1:]
    if phone.startswith("+"):
        return phone[1:]
    return phone


def _generate_password() -> tuple[str, str]:
    """Returns (password, timestamp) for STK push."""
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    raw = settings.MPESA_SHORTCODE + settings.MPESA_PASSKEY + timestamp
    password = base64.b64encode(raw.encode()).decode()
    return password, timestamp


async def _get_access_token() -> str:
    """Fetch OAuth token from Daraja."""
    url = f"{settings.MPESA_BASE_URL}/oauth/v1/generate?grant_type=client_credentials"
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            url,
            auth=(settings.MPESA_CONSUMER_KEY, settings.MPESA_CONSUMER_SECRET),
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()["access_token"]


# ── Subscription DB helpers ───────────────────────────────────────────────────

def get_or_create_subscription(user_id: str) -> dict:
    """Returns the user's subscription row, creating it if it doesn't exist."""
    res = supabase.table("subscriptions").select("*").eq("user_id", user_id).execute()
    if res.data:
        return res.data[0]
    insert = supabase.table("subscriptions").insert({
        "user_id":        user_id,
        "status":         "free",
        "questions_used": 0,
    }).execute()
    return insert.data[0]


def check_and_enforce_limit(user_id: str) -> dict:
    """
    Returns subscription info. Raises ValueError if free-tier limit exceeded.
    Lazily expires paid subscriptions past their expiry date.
    """
    sub = get_or_create_subscription(user_id)

    # Lazy expiry — downgrade to free if paid tier has expired
    if sub["status"] == "paid" and sub.get("expires_at"):
        expires_at = datetime.fromisoformat(sub["expires_at"].replace("Z", "+00:00"))
        if datetime.now(timezone.utc) > expires_at:
            supabase.table("subscriptions").update({
                "status": "free",
            }).eq("user_id", user_id).execute()
            sub["status"] = "free"

    # Free tier limit
    if sub["status"] == "free" and sub["questions_used"] >= 5:
        raise ValueError("free_limit_reached")

    return sub


def increment_question_count(user_id: str) -> None:
    """
    Atomically increments questions_used for free-tier users only.
    Uses a Postgres function to avoid race conditions.
    """
    supabase.rpc("increment_questions_used", {"p_user_id": user_id}).execute()


def get_payment_status(user_id: str) -> dict:
    """
    Called by the frontend to poll payment status after STK push.
    Returns current subscription status so the UI can update without a full refresh.
    """
    sub = get_or_create_subscription(user_id)
    return {
        "status":         sub["status"],
        "questions_used": sub["questions_used"],
        "expires_at":     sub.get("expires_at"),
    }


# ── Payment logging ───────────────────────────────────────────────────────────

def _log_payment(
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
        supabase.table("payment_logs").insert({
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


# ── STK Push ──────────────────────────────────────────────────────────────────

async def initiate_stk_push(user_id: str, phone: str) -> dict:
    """
    Validates phone, checks for active subscription,
    then triggers M-Pesa STK push.
    """
    # Block if user already has an active paid subscription
    sub = get_or_create_subscription(user_id)
    if sub["status"] == "paid" and sub.get("expires_at"):
        expires_at = datetime.fromisoformat(sub["expires_at"].replace("Z", "+00:00"))
        if datetime.now(timezone.utc) < expires_at:
            raise ValueError("active_subscription")

    # Validate phone before hitting Daraja
    _validate_phone(phone)

    token = await _get_access_token()
    password, timestamp = _generate_password()
    msisdn = _format_phone(phone)

    payload = {
        "BusinessShortCode": settings.MPESA_SHORTCODE,
        "Password":          password,
        "Timestamp":         timestamp,
        "TransactionType":   "CustomerPayBillOnline",
        "Amount":            settings.MPESA_AMOUNT,
        "PartyA":            msisdn,
        "PartyB":            settings.MPESA_SHORTCODE,
        "PhoneNumber":       msisdn,
        "CallBackURL":       settings.MPESA_CALLBACK_URL,
        "AccountReference":  "MwalimuMkononi",
        "TransactionDesc":   "28-day subscription",
    }

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{settings.MPESA_BASE_URL}/mpesa/stkpush/v1/processrequest",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()

    checkout_id = data.get("CheckoutRequestID")

    # Store checkout ID in pending_checkout_id — separate from confirmed receipt
    supabase.table("subscriptions").update({
        "phone":               phone,
        "pending_checkout_id": checkout_id,
    }).eq("user_id", user_id).execute()

    print(f"✅ STK push initiated for user {user_id}, checkout: {checkout_id}")
    return data


# ── Callback handler ──────────────────────────────────────────────────────────

def process_callback(body: dict) -> None:
    """
    Called by Daraja after payment completes or fails.
    Uses pending_checkout_id to match the subscription row —
    this preserves the confirmed mpesa_receipt from previous payments.
    """
    stk_callback = body.get("Body", {}).get("stkCallback", {})
    result_code  = stk_callback.get("ResultCode", -1)
    result_desc  = stk_callback.get("ResultDesc", "Unknown")
    checkout_id  = stk_callback.get("CheckoutRequestID")

    # Extract metadata
    items   = stk_callback.get("CallbackMetadata", {}).get("Item", [])
    receipt = next((i["Value"] for i in items if i["Name"] == "MpesaReceiptNumber"), None)
    amount  = next((i["Value"] for i in items if i["Name"] == "Amount"), None)
    phone   = next((i["Value"] for i in items if i["Name"] == "PhoneNumber"), None)

    # Find the subscription row by pending_checkout_id
    res = supabase.table("subscriptions") \
        .select("*") \
        .eq("pending_checkout_id", checkout_id) \
        .execute()

    user_id = res.data[0]["user_id"] if res.data else None

    # Log every callback regardless of outcome
    _log_payment(
        checkout_request_id=checkout_id,
        result_code=result_code,
        result_desc=result_desc,
        mpesa_receipt=receipt,
        phone=str(phone) if phone else None,
        amount=int(amount) if amount else None,
        user_id=user_id,
        raw_callback=body,
    )

    if result_code != 0:
        print(f"⚠️ Payment failed/cancelled for checkout {checkout_id}: {result_desc}")
        return

    if not res.data:
        print(f"⚠️ No subscription found for pending checkout ID: {checkout_id}")
        return

    sub = res.data[0]

    # Duplicate callback protection — already activated, ignore
    if sub["status"] == "paid" and sub.get("mpesa_receipt") == receipt:
        print(f"ℹ️ Duplicate callback ignored for checkout {checkout_id}")
        return

    # Activate subscription for 28 days
    now        = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=28)

    supabase.table("subscriptions").update({
        "status":               "paid",
        "paid_at":              now.isoformat(),
        "expires_at":           expires_at.isoformat(),
        "mpesa_receipt":        receipt,        # confirmed receipt stored here
        "pending_checkout_id":  None,           # clear pending after confirmation
        "questions_used":       0,              # reset on upgrade/renewal
    }).eq("pending_checkout_id", checkout_id).execute()

    print(f"✅ Subscription activated for user {user_id}, expires {expires_at.date()}")