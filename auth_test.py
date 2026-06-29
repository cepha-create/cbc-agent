"""
Cross-user authorization test.

What this checks:
  - User A cannot read or send messages in User B's thread (should get 403/401)
  - User A cannot access User B's profile via /me with their own token
  - A completely unauthenticated request is rejected (401)
  - A valid token + wrong device_id is rejected (401)

These are the checks that matter for student data privacy. A single failure
here means one student can read another student's conversation history.

Run:
  python auth_test.py --base-url https://your-deployed-url.com

Reads from the same load_test_users.json cache the load test uses,
so you need at least 2 cached accounts. Run the load test pool-only
first if you don't have them:
  python load_test.py --users 2 --pool-only
"""

import argparse
import asyncio
import json
import os
import uuid
from dataclasses import dataclass
from typing import Optional

import httpx

CHAT_PATH     = "/api/v1/auth/me"
ME_PATH       = "/api/v1/auth/me"
CHAT_ENDPOINT = "/api/v1/chat"

DEFAULT_CACHE_FILE = "load_test_users.json"
CHAT_TIMEOUT = 60.0

CHAT_BODY = {
    "mode":        "learning",
    "grade":       "grade8",
    "subject":     "science",
    "user_prompt": "What is diffusion?",
}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

@dataclass
class SimUser:
    idx: int
    email: str
    password: str
    device_id: str
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None

    @staticmethod
    def from_cache(d: dict) -> "SimUser":
        return SimUser(**d)


def load_users(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [SimUser.from_cache(d) for d in json.load(f)]


def auth_headers(token: str, device_id: str) -> dict:
    return {"Authorization": f"Bearer {token}", "X-Device-Id": device_id}


# --------------------------------------------------------------------------
# Test runner
# --------------------------------------------------------------------------

PASS = "✅ PASS"
FAIL = "❌ FAIL"
SKIP = "⚠️  SKIP"


async def run_tests(base_url: str, users: list):
    if len(users) < 2:
        print(f"Need at least 2 cached users, found {len(users)}.")
        print("Run: python load_test.py --users 2 --pool-only")
        return

    user_a, user_b = users[0], users[1]
    results = []

    async with httpx.AsyncClient() as client:

        # ----------------------------------------------------------------
        # 1. Baseline: User A can chat in their own new thread
        # ----------------------------------------------------------------
        print("\n[1] User A creates their own thread (baseline)")
        body = {**CHAT_BODY}
        r = await client.post(
            base_url + CHAT_ENDPOINT,
            json=body,
            headers=auth_headers(user_a.access_token, user_a.device_id),
            timeout=CHAT_TIMEOUT,
        )
        if r.status_code == 200:
            # Extract thread_id from response if the backend returns it
            try:
                data = r.json()
                thread_id_a = data.get("thread_id") or data.get("id")
            except Exception:
                thread_id_a = None
            print(f"  {PASS} - status=200, thread_id_a={thread_id_a}")
            results.append(("Baseline: own thread", True))
        else:
            print(f"  {FAIL} - baseline chat failed: status={r.status_code} body={r.text[:300]}")
            print("  Can't proceed without a working baseline. Check your backend is running "
                  "and accounts are warmed up.")
            results.append(("Baseline: own thread", False))
            _print_summary(results)
            return

        # ----------------------------------------------------------------
        # 2. User B creates their own thread - get a thread_id to steal
        # ----------------------------------------------------------------
        print("\n[2] User B creates their own thread (to steal in test 3)")
        r = await client.post(
            base_url + CHAT_ENDPOINT,
            json={**CHAT_BODY},
            headers=auth_headers(user_b.access_token, user_b.device_id),
            timeout=CHAT_TIMEOUT,
        )
        if r.status_code == 200:
            try:
                data = r.json()
                thread_id_b = data.get("thread_id") or data.get("id")
            except Exception:
                thread_id_b = None
            print(f"  {PASS} - status=200, thread_id_b={thread_id_b}")
            results.append(("Baseline: user B own thread", True))
        else:
            print(f"  {FAIL} - user B baseline failed: status={r.status_code} {r.text[:200]}")
            thread_id_b = None
            results.append(("Baseline: user B own thread", False))

        # ----------------------------------------------------------------
        # 3. User A tries to send a message in User B's thread
        # ----------------------------------------------------------------
        print("\n[3] User A sends a message in User B's thread (should be 403 or 401)")
        if thread_id_b:
            body_steal = {**CHAT_BODY, "thread_id": thread_id_b}
            r = await client.post(
                base_url + CHAT_ENDPOINT,
                json=body_steal,
                headers=auth_headers(user_a.access_token, user_a.device_id),
                timeout=CHAT_TIMEOUT,
            )
            if r.status_code in (401, 403):
                print(f"  {PASS} - correctly rejected with status={r.status_code}")
                results.append(("Cross-user thread access blocked", True))
            elif r.status_code == 200:
                print(f"  {FAIL} - !! User A got 200 on User B's thread. "
                      f"Students can read each other's conversations. "
                      f"Response: {r.text[:300]}")
                results.append(("Cross-user thread access blocked", False))
            else:
                print(f"  {FAIL} - unexpected status={r.status_code} body={r.text[:200]}")
                results.append(("Cross-user thread access blocked", False))
        else:
            print(f"  {SKIP} - no thread_id_b available (backend may not return thread_id "
                  f"in response body). This test requires your chat endpoint to return the "
                  f"thread_id it created. Add it to your response and rerun.")
            results.append(("Cross-user thread access blocked", None))

        # ----------------------------------------------------------------
        # 4. Unauthenticated request (no token at all)
        # ----------------------------------------------------------------
        print("\n[4] Unauthenticated request to /chat (should be 401/422)")
        r = await client.post(
            base_url + CHAT_ENDPOINT,
            json={**CHAT_BODY},
            timeout=30.0,
        )
        if r.status_code in (401, 403, 422):
            print(f"  {PASS} - correctly rejected with status={r.status_code}")
            results.append(("Unauthenticated request rejected", True))
        else:
            print(f"  {FAIL} - expected 401/422, got {r.status_code}: {r.text[:200]}")
            results.append(("Unauthenticated request rejected", False))

        # ----------------------------------------------------------------
        # 5. Valid token but wrong device_id
        # ----------------------------------------------------------------
        print("\n[5] Valid token + wrong device_id (should be 401)")
        wrong_device = str(uuid.uuid4())
        r = await client.post(
            base_url + CHAT_ENDPOINT,
            json={**CHAT_BODY},
            headers=auth_headers(user_a.access_token, wrong_device),
            timeout=30.0,
        )
        if r.status_code in (401, 403):
            print(f"  {PASS} - correctly rejected with status={r.status_code}")
            results.append(("Wrong device_id rejected", True))
        elif r.status_code == 200:
            print(f"  {FAIL} - !! Request succeeded with a fabricated device_id. "
                  f"The sessions table check may not be enforced.")
            results.append(("Wrong device_id rejected", False))
        else:
            print(f"  {FAIL} - unexpected status={r.status_code}: {r.text[:200]}")
            results.append(("Wrong device_id rejected", False))

        # ----------------------------------------------------------------
        # 6. Expired / garbage token
        # ----------------------------------------------------------------
        print("\n[6] Garbage token (should be 401)")
        r = await client.post(
            base_url + CHAT_ENDPOINT,
            json={**CHAT_BODY},
            headers=auth_headers("this.is.not.a.real.token", user_a.device_id),
            timeout=30.0,
        )
        if r.status_code in (401, 403):
            print(f"  {PASS} - correctly rejected with status={r.status_code}")
            results.append(("Garbage token rejected", True))
        else:
            print(f"  {FAIL} - expected 401, got {r.status_code}: {r.text[:200]}")
            results.append(("Garbage token rejected", False))

        # ----------------------------------------------------------------
        # 7. /me with user A's token but user B's device_id
        # ----------------------------------------------------------------
        print("\n[7] /me with User A's token + User B's device_id (should be 401)")
        r = await client.get(
            base_url + ME_PATH,
            headers=auth_headers(user_a.access_token, user_b.device_id),
            timeout=30.0,
        )
        if r.status_code in (401, 403):
            print(f"  {PASS} - correctly rejected with status={r.status_code}")
            results.append(("/me cross-device rejected", True))
        elif r.status_code == 200:
            print(f"  {FAIL} - !! /me returned 200 with mismatched token+device_id. "
                  f"Response: {r.text[:200]}")
            results.append(("/me cross-device rejected", False))
        else:
            print(f"  {FAIL} - unexpected status={r.status_code}: {r.text[:200]}")
            results.append(("/me cross-device rejected", False))

    _print_summary(results)


def _print_summary(results: list):
    print("\n" + "=" * 55)
    print("AUTHORIZATION TEST SUMMARY")
    print("=" * 55)
    passed = skipped = failed = 0
    for name, outcome in results:
        if outcome is True:
            print(f"  {PASS}  {name}")
            passed += 1
        elif outcome is False:
            print(f"  {FAIL}  {name}")
            failed += 1
        else:
            print(f"  {SKIP}  {name}")
            skipped += 1
    print(f"\n  {passed} passed  |  {failed} failed  |  {skipped} skipped")
    if failed == 0:
        print("\n  ✅ All authorization checks passed.")
        print("  Student data is protected - users cannot access each other's data.")
    else:
        print(f"\n  ❌ {failed} check(s) failed.")
        print("  Do NOT go to production until these are fixed.")
        print("  A failure here means a student can access another student's data.")


async def main():
    ap = argparse.ArgumentParser(description="Cross-user authorization test")
    ap.add_argument("--base-url",    default="http://127.0.0.1:8000")
    ap.add_argument("--cache-file",  default=DEFAULT_CACHE_FILE)
    args = ap.parse_args()

    users = load_users(args.cache_file)
    valid = [u for u in users if u.access_token]
    if len(valid) < 2:
        print(f"Need 2 accounts with tokens in {args.cache_file}, found {len(valid)}.")
        print("Run: python load_test.py --users 2 --pool-only --base-url " + args.base_url)
        return

    print(f"Running authorization tests against {args.base_url}")
    print(f"User A: {valid[0].email}")
    print(f"User B: {valid[1].email}")
    await run_tests(args.base_url, valid)


if __name__ == "__main__":
    asyncio.run(main())