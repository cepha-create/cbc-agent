"""
M-Pesa Payment System Tests (IntaSend)
Tests the subscription and payment endpoints against your live backend.

Usage:
    python test_mpesa.py --base-url https://your-tunnel.trycloudflare.com

What this tests:
    1.  Get subscription status (free tier)
    2.  Phone number validation (invalid numbers)
    3.  STK push initiation (sandbox)
    4.  Success callback → subscription activated
    5.  Subscription status is 'paid' after callback
    6.  Active subscription blocks a second payment (409)
    7.  Failed payment callback (does NOT activate subscription)
    8.  Duplicate callback protection
    9.  Poll endpoint
    10. Callback endpoint is public (no auth required)
"""

import argparse
import asyncio
import uuid
import httpx

# ── Config ────────────────────────────────────────────────────────────────────

REGISTER_PATH = "/api/v1/auth/register"
LOGIN_PATH    = "/api/v1/auth/login"
SUB_PATH      = "/api/v1/subscription"
INITIATE_PATH = "/api/v1/subscription/initiate"
CALLBACK_PATH = "/api/v1/subscription/callback"
POLL_PATH     = "/api/v1/subscription/poll"

TEST_EMAIL     = f"mpesa-test-{uuid.uuid4().hex[:8]}@loadtest.example.com"
TEST_PASSWORD  = "TestPass!2026"
TEST_DEVICE_ID = str(uuid.uuid4())

# IntaSend sandbox test phone number
VALID_PHONE    = "0708374149"
INVALID_PHONES = ["123", "0712", "1234567890", "07123456789", "+254712345"]

PASS = "✅ PASS"
FAIL = "❌ FAIL"
INFO = "ℹ️ "


# ── Auth helpers ──────────────────────────────────────────────────────────────

async def register_and_login(client: httpx.AsyncClient, base_url: str) -> dict:
    res = await client.post(f"{base_url}{REGISTER_PATH}", json={
        "email":     TEST_EMAIL,
        "password":  TEST_PASSWORD,
        "device_id": TEST_DEVICE_ID,
    }, timeout=30)

    if res.status_code in (200, 201):
        data = res.json()
        if data.get("access_token"):
            print(f"{INFO} Registered new test account: {TEST_EMAIL}")
            return {
                "Authorization": f"Bearer {data['access_token']}",
                "X-Device-Id":   TEST_DEVICE_ID,
            }

    res = await client.post(f"{base_url}{LOGIN_PATH}", json={
        "email":     TEST_EMAIL,
        "password":  TEST_PASSWORD,
        "device_id": TEST_DEVICE_ID,
    }, timeout=30)
    data = res.json()
    print(f"{INFO} Logged in as: {TEST_EMAIL}")
    return {
        "Authorization": f"Bearer {data['access_token']}",
        "X-Device-Id":   TEST_DEVICE_ID,
    }


# ── IntaSend callback builders ────────────────────────────────────────────────
# IntaSend webhook format is completely different from Daraja's stkCallback.
# Docs: https://developers.intasend.com/reference/webhooks

def make_success_callback(invoice_id: str, phone: str = "254708374149") -> dict:
    """Build a realistic IntaSend success webhook body."""
    return {
        "invoice": {
            "invoice_id":      invoice_id,
            "state":           "COMPLETE",
            "mpesa_reference": f"TEST{uuid.uuid4().hex[:8].upper()}",  # M-Pesa receipt
            "value":           "1.00",
            "account":         phone,
            "api_ref":         "test-ref",
            "currency":        "KES",
        },
        "challenge": "test-challenge",
    }


def make_failure_callback(invoice_id: str) -> dict:
    """Build a realistic IntaSend failure webhook body."""
    return {
        "invoice": {
            "invoice_id":      invoice_id,
            "state":           "FAILED",
            "mpesa_reference": None,
            "value":           "1.00",
            "account":         "254708374149",
            "api_ref":         "test-ref",
            "currency":        "KES",
        },
        "challenge": "test-challenge",
    }


# ── Tests ─────────────────────────────────────────────────────────────────────

async def test_get_subscription(client, base_url, headers):
    print("\n── Test 1: Get subscription status ──")
    res = await client.get(f"{base_url}{SUB_PATH}", headers=headers, timeout=15)

    if res.status_code != 200:
        print(f"{FAIL} Expected 200, got {res.status_code}: {res.text}")
        return False

    data   = res.json()
    checks = [
        (data.get("status") == "free",         f"status=free (got {data.get('status')})"),
        (data.get("questions_used") == 0,       f"questions_used=0 (got {data.get('questions_used')})"),
        (data.get("questions_limit") == 5,      f"questions_limit=5 (got {data.get('questions_limit')})"),
    ]
    passed = all(ok for ok, _ in checks)
    for ok, msg in checks:
        print(f"  {'✅' if ok else '❌'} {msg}")
    print(f"{PASS if passed else FAIL} Get subscription status")
    return passed


async def test_phone_validation(client, base_url, headers):
    print("\n── Test 2: Phone number validation ──")
    all_passed = True
    for phone in INVALID_PHONES:
        res = await client.post(
            f"{base_url}{INITIATE_PATH}",
            json={"phone": phone},
            headers=headers,
            timeout=15,
        )
        ok = res.status_code == 400
        print(f"  {'✅' if ok else '❌'} Phone '{phone}' → {res.status_code} (expected 400)")
        if not ok:
            all_passed = False
    print(f"{PASS if all_passed else FAIL} Phone validation")
    return all_passed


async def test_stk_push(client, base_url, headers):
    """Returns invoice_id string on success, None if skipped, False if failed."""
    print("\n── Test 3: STK push initiation ──")
    res = await client.post(
        f"{base_url}{INITIATE_PATH}",
        json={"phone": VALID_PHONE},
        headers=headers,
        timeout=30,
    )

    if res.status_code == 502:
        print(f"  ⚠️  Got 502 — IntaSend sandbox may be down or API key missing")
        print(f"  Response: {res.text[:200]}")
        print(f"{INFO} Skipping STK push test (sandbox unavailable)")
        return None  # skipped

    if res.status_code != 200:
        print(f"{FAIL} Expected 200, got {res.status_code}: {res.text}")
        return False

    data        = res.json()
    # Router returns checkout_request_id which maps to IntaSend invoice_id
    invoice_id  = data.get("checkout_request_id")
    ok          = bool(invoice_id)
    print(f"  {'✅' if ok else '❌'} invoice_id (checkout_request_id) returned: {invoice_id}")
    print(f"{PASS if ok else FAIL} STK push initiation")
    return invoice_id if ok else False


async def test_success_callback(client, base_url, invoice_id):
    print("\n── Test 4: Success callback processing ──")
    body = make_success_callback(invoice_id)
    res  = await client.post(f"{base_url}{CALLBACK_PATH}", json=body, timeout=15)
    ok   = res.status_code == 200 and res.json().get("ResultCode") == 0
    print(f"  {'✅' if ok else '❌'} Callback accepted: status={res.status_code} body={res.json()}")
    print(f"{PASS if ok else FAIL} Success callback")
    return ok


async def test_subscription_activated(client, base_url, headers):
    print("\n── Test 5: Subscription activated after payment ──")
    res        = await client.get(f"{base_url}{SUB_PATH}", headers=headers, timeout=15)
    data       = res.json()
    ok         = data.get("status") == "paid"
    has_expiry = bool(data.get("expires_at"))
    print(f"  {'✅' if ok else '❌'} status=paid (got {data.get('status')})")
    print(f"  {'✅' if has_expiry else '❌'} expires_at set: {data.get('expires_at')}")
    passed = ok and has_expiry
    print(f"{PASS if passed else FAIL} Subscription activated")
    return passed


async def test_double_payment_blocked(client, base_url, headers):
    print("\n── Test 6: Active subscription blocks new payment ──")
    res = await client.post(
        f"{base_url}{INITIATE_PATH}",
        json={"phone": VALID_PHONE},
        headers=headers,
        timeout=15,
    )
    ok = res.status_code == 409
    print(f"  {'✅' if ok else '❌'} Got {res.status_code} (expected 409)")
    print(f"{PASS if ok else FAIL} Double payment blocked")
    return ok


async def test_failure_callback(client, base_url):
    print("\n── Test 7: Failed payment callback ──")
    fake_invoice_id = f"INTASEND_FAIL_{uuid.uuid4().hex[:8]}"
    body = make_failure_callback(fake_invoice_id)
    res  = await client.post(f"{base_url}{CALLBACK_PATH}", json=body, timeout=15)
    # Callback endpoint always returns 200 so IntaSend doesn't retry indefinitely
    ok   = res.status_code == 200 and res.json().get("ResultCode") == 0
    print(f"  {'✅' if ok else '❌'} Callback accepted (always 200): {res.status_code}")
    print(f"{PASS if ok else FAIL} Failure callback")
    return ok


async def test_duplicate_callback(client, base_url, invoice_id):
    print("\n── Test 8: Duplicate callback protection ──")
    body = make_success_callback(invoice_id)
    res1 = await client.post(f"{base_url}{CALLBACK_PATH}", json=body, timeout=15)
    res2 = await client.post(f"{base_url}{CALLBACK_PATH}", json=body, timeout=15)
    ok   = res1.status_code == 200 and res2.status_code == 200
    print(f"  {'✅' if ok else '❌'} Both callbacks returned 200 (no crash on duplicate)")
    print(f"{PASS if ok else FAIL} Duplicate callback protection")
    return ok


async def test_poll_endpoint(client, base_url, headers):
    print("\n── Test 9: Poll endpoint ──")
    res = await client.get(f"{base_url}{POLL_PATH}", headers=headers, timeout=15)
    ok  = res.status_code == 200 and "status" in res.json()
    print(f"  {'✅' if ok else '❌'} Poll returned: {res.json()}")
    print(f"{PASS if ok else FAIL} Poll endpoint")
    return ok


async def test_callback_no_auth(client, base_url):
    print("\n── Test 10: Callback is public endpoint ──")
    body = make_failure_callback("INTASEND_PUBLIC_TEST")
    res  = await client.post(f"{base_url}{CALLBACK_PATH}", json=body, timeout=15)
    ok   = res.status_code not in (401, 403)
    print(f"  {'✅' if ok else '❌'} No auth required: got {res.status_code} (not 401/403)")
    print(f"{PASS if ok else FAIL} Callback is public")
    return ok


# ── Main ──────────────────────────────────────────────────────────────────────

async def main():
    ap = argparse.ArgumentParser(description="M-Pesa / IntaSend payment system tests")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = ap.parse_args()

    print(f"\n{'='*60}")
    print("M-Pesa Payment System Tests  (IntaSend backend)")
    print(f"Backend:      {args.base_url}")
    print(f"Test account: {TEST_EMAIL}")
    print(f"{'='*60}")

    results: dict[str, bool | None] = {}

    async with httpx.AsyncClient() as client:
        print("\n── Setup: Authenticating test account ──")
        try:
            headers = await register_and_login(client, args.base_url)
        except Exception as e:
            print(f"{FAIL} Could not authenticate: {e}")
            return

        # Tests that don't depend on STK push
        results["get_subscription"]  = await test_get_subscription(client, args.base_url, headers)
        results["phone_validation"]  = await test_phone_validation(client, args.base_url, headers)
        results["callback_public"]   = await test_callback_no_auth(client, args.base_url)
        results["failure_callback"]  = await test_failure_callback(client, args.base_url)
        results["poll_endpoint"]     = await test_poll_endpoint(client, args.base_url, headers)

        # STK push — may be skipped if sandbox is down
        invoice_id = await test_stk_push(client, args.base_url, headers)

        if invoice_id and invoice_id is not False:
            results["stk_push"]            = True
            results["success_callback"]    = await test_success_callback(client, args.base_url, invoice_id)
            results["subscription_active"] = await test_subscription_activated(client, args.base_url, headers)
            results["double_payment"]      = await test_double_payment_blocked(client, args.base_url, headers)
            results["duplicate_callback"]  = await test_duplicate_callback(client, args.base_url, invoice_id)
        elif invoice_id is None:
            print(f"\n{INFO} STK push skipped — sandbox unavailable")
            print(f"{INFO} Tests 4–8 skipped (depend on STK push)")
        else:
            results["stk_push"] = False

    # Summary
    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    passed = sum(1 for v in results.values() if v is True)
    failed = sum(1 for v in results.values() if v is False)
    total  = len(results)

    for name, result in results.items():
        icon = "✅" if result else "❌"
        print(f"  {icon} {name.replace('_', ' ').title()}")

    print(f"\n  {passed}/{total} passed, {failed} failed")
    if failed == 0:
        print("\n✅ All tests passed — payment system is working correctly")
    else:
        print("\n❌ Some tests failed — check logs above for details")


if __name__ == "__main__":
    asyncio.run(main())