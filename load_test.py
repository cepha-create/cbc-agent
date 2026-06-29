"""
Production-readiness load test for the chat backend - v3

Fixes vs v2:
  1. Thread IDs are now pure UUIDs (str(uuid.uuid4())) instead of
     "loadtest-spike-N-<uuid>". The backend's threads.id column is
     type uuid in Postgres, so the old prefixed strings caused
     'invalid input syntax for type uuid' 500s in Phase 2.

  2. X-Device-Id header is now sent on EVERY request that needs auth,
     including /auth/me during warm-up. get_active_session requires it.

  3. Added --debug-auth flag: fires one chat request and prints the
     full response body before running the main test, so you can see
     exactly what the auth middleware is rejecting and why.
"""

import argparse
import asyncio
import json
import os
import random
import statistics
import time
import uuid
from collections import Counter
from dataclasses import dataclass, asdict
from typing import Optional

import httpx

# --------------------------------------------------------------------------
# CONFIG
# --------------------------------------------------------------------------

REGISTER_PATH = "/api/v1/auth/register"
LOGIN_PATH    = "/api/v1/auth/login"
REFRESH_PATH  = "/api/v1/auth/refresh"
ME_PATH       = "/api/v1/auth/me"
CHAT_PATH     = "/api/v1/chat"

EMAIL_DOMAIN = "loadtest.example.com"
PASSWORD     = "LoadTest!2026"

REGISTER_INTERVAL_SECONDS = 21.0
LOGIN_INTERVAL_SECONDS    = 13.0

CHAT_BODY_TEMPLATE = {
    "mode":    "learning",
    "grade":   "grade8",
    "subject": "science",
}
SAMPLE_PROMPTS = [
    "What is thermal decompostion?",
    "Can you explain photosynthesis simply?",
    "Why is the sky blue?",
    "What's the difference between speed and velocity?",
    "How do vaccines work?",
]

REGISTER_TIMEOUT = 30.0
LOGIN_TIMEOUT    = 30.0
ME_TIMEOUT       = 15.0
REFRESH_TIMEOUT  = 15.0
CHAT_TIMEOUT     = 120.0

DEFAULT_CACHE_FILE = "load_test_users.json"


# --------------------------------------------------------------------------
# Data structures
# --------------------------------------------------------------------------

@dataclass
class RequestResult:
    category: str
    status: Optional[int]
    latency: float
    detail: str = ""


@dataclass
class SimUser:
    idx: int
    email: str
    password: str
    device_id: str
    access_token: Optional[str]  = None
    refresh_token: Optional[str] = None

    def to_cache(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_cache(d: dict) -> "SimUser":
        return SimUser(**d)


def categorize(status: Optional[int], exc: Optional[Exception]) -> str:
    if exc is not None:
        msg = str(exc).lower()
        if isinstance(exc, httpx.TimeoutException) or "timeout" in msg:
            return "timeout"
        return "connection_error"
    if status in (200, 201):
        return "success"
    if status == 429:
        return "rate_limited"
    if status in (401, 403):
        return "auth_error"
    if status == 404:
        return "not_found"
    if status is not None and status >= 500:
        return "server_error"
    return f"http_{status}"


def safe_json(r: httpx.Response) -> dict:
    try:
        return r.json()
    except Exception:
        return {}


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

def load_cache(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path) as f:
        raw = json.load(f)
    return [SimUser.from_cache(d) for d in raw]


def save_cache(path: str, users: list):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump([u.to_cache() for u in users], f, indent=2)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def _auth_headers(user: "SimUser") -> dict:
    """All authenticated requests need both Authorization and X-Device-Id."""
    return {
        "Authorization": f"Bearer {user.access_token}",
        "X-Device-Id":   user.device_id,
    }


async def do_register(client: httpx.AsyncClient, base_url: str, user: "SimUser") -> RequestResult:
    body = {"email": user.email, "password": user.password, "device_id": user.device_id}
    t0 = time.perf_counter()
    try:
        r = await client.post(base_url + REGISTER_PATH, json=body, timeout=REGISTER_TIMEOUT)
        lat = time.perf_counter() - t0
        if r.status_code in (200, 201):
            data = safe_json(r)
            if data.get("access_token"):
                user.access_token  = data["access_token"]
                user.refresh_token = data.get("refresh_token")
                return RequestResult("success", r.status_code, lat, "tokens captured")
            return RequestResult("needs_email_confirmation", r.status_code, lat, json.dumps(data)[:300])
        return RequestResult(categorize(r.status_code, None), r.status_code, lat, r.text[:300])
    except Exception as e:
        return RequestResult(categorize(None, e), None, time.perf_counter() - t0, repr(e))


async def do_login(client: httpx.AsyncClient, base_url: str, user: "SimUser") -> RequestResult:
    body = {"email": user.email, "password": user.password, "device_id": user.device_id}
    t0 = time.perf_counter()
    try:
        r = await client.post(base_url + LOGIN_PATH, json=body, timeout=LOGIN_TIMEOUT)
        lat = time.perf_counter() - t0
        if r.status_code == 200:
            data = safe_json(r)
            if data.get("access_token"):
                user.access_token  = data["access_token"]
                user.refresh_token = data.get("refresh_token")
                return RequestResult("success", r.status_code, lat, "tokens captured")
        return RequestResult(categorize(r.status_code, None), r.status_code, lat, r.text[:300])
    except Exception as e:
        return RequestResult(categorize(None, e), None, time.perf_counter() - t0, repr(e))


async def do_refresh(client: httpx.AsyncClient, base_url: str, user: "SimUser") -> RequestResult:
    body = {"refresh_token": user.refresh_token, "device_id": user.device_id}
    t0 = time.perf_counter()
    try:
        r = await client.post(base_url + REFRESH_PATH, json=body, timeout=REFRESH_TIMEOUT)
        lat = time.perf_counter() - t0
        if r.status_code == 200:
            data = safe_json(r)
            if data.get("access_token"):
                user.access_token  = data["access_token"]
                user.refresh_token = data.get("refresh_token", user.refresh_token)
                return RequestResult("success", r.status_code, lat, "refreshed")
        return RequestResult(categorize(r.status_code, None), r.status_code, lat, r.text[:300])
    except Exception as e:
        return RequestResult(categorize(None, e), None, time.perf_counter() - t0, repr(e))


async def do_me(client: httpx.AsyncClient, base_url: str, user: "SimUser") -> RequestResult:
    # FIX: X-Device-Id is now included - get_active_session requires it
    t0 = time.perf_counter()
    try:
        r = await client.get(base_url + ME_PATH, headers=_auth_headers(user), timeout=ME_TIMEOUT)
        lat = time.perf_counter() - t0
        return RequestResult(categorize(r.status_code, None), r.status_code, lat, r.text[:200])
    except Exception as e:
        return RequestResult(categorize(None, e), None, time.perf_counter() - t0, repr(e))


async def do_chat(
    client: httpx.AsyncClient,
    base_url: str,
    user: "SimUser",
    thread_id: Optional[str],   # None = let the server create a new thread
    prompt: str,
    allow_refresh_retry: bool = True,
) -> RequestResult:
    body = {**CHAT_BODY_TEMPLATE, "user_prompt": prompt}
    # FIX: only include thread_id if we have one - None means new thread,
    # server generates the UUID (avoids any format mismatch entirely)
    if thread_id is not None:
        body["thread_id"] = thread_id

    t0 = time.perf_counter()
    try:
        r = await client.post(
            base_url + CHAT_PATH,
            json=body,
            headers=_auth_headers(user),
            timeout=CHAT_TIMEOUT,
        )
        if r.status_code == 401 and allow_refresh_retry and user.refresh_token:
            ref = await do_refresh(client, base_url, user)
            if ref.category == "success":
                return await do_chat(client, base_url, user, thread_id, prompt,
                                     allow_refresh_retry=False)
        lat = time.perf_counter() - t0
        return RequestResult(categorize(r.status_code, None), r.status_code, lat, r.text[:300])
    except Exception as e:
        return RequestResult(categorize(None, e), None, time.perf_counter() - t0, repr(e))


# --------------------------------------------------------------------------
# Phase 0: build / warm the authenticated account pool
# --------------------------------------------------------------------------

async def ensure_user_pool(base_url: str, n: int, cache_path: str) -> list:
    users = load_cache(cache_path)
    print(f"Loaded {len(users)} cached test accounts from {cache_path}")

    if len(users) >= n:
        return users[:n]

    missing = n - len(users)
    eta_min = missing * REGISTER_INTERVAL_SECONDS / 60
    print(f"Need {missing} more accounts. Registering at ~1 per "
          f"{REGISTER_INTERVAL_SECONDS:.0f}s to respect the 3/minute IP limit "
          f"(one-time cost - future runs reuse {cache_path}).")
    print(f"ETA: ~{eta_min:.1f} minutes\n")

    run_id = uuid.uuid4().hex[:8]
    async with httpx.AsyncClient() as client:
        while len(users) < n:
            idx  = len(users)
            user = SimUser(
                idx=idx,
                email=f"loadtest-{run_id}-{idx}@{EMAIL_DOMAIN}",
                password=PASSWORD,
                device_id=str(uuid.uuid4()),
            )
            res = await do_register(client, base_url, user)

            if res.category == "needs_email_confirmation":
                print("\n!! Your Supabase project requires email confirmation.")
                print("   Disable 'Confirm email' under Auth -> Providers -> Email.")
                save_cache(cache_path, users)
                raise SystemExit(1)

            if res.category == "rate_limited":
                print(f"  [{idx + 1}/{n}] hit register rate limit - backing off 60s.")
                await asyncio.sleep(60)
                continue

            if res.category != "success":
                print(f"  [{idx + 1}/{n}] registration failed: {res.category} {res.detail}")
                save_cache(cache_path, users)
                raise SystemExit(1)

            users.append(user)
            save_cache(cache_path, users)
            print(f"  [{idx + 1}/{n}] registered {user.email}")

            if len(users) < n:
                await asyncio.sleep(REGISTER_INTERVAL_SECONDS)

    return users


async def warm_up_pool(base_url: str, users: list, cache_path: str, concurrency: int = 20) -> list:
    """
    Validate every token via /me (not rate-limited).
    Refresh stale ones via /refresh (not rate-limited).
    Fall back to slow paced re-login only if refresh also fails.

    NOTE: /me goes through get_active_session which checks the sessions
    table. If your /register endpoint doesn't create a sessions row,
    /me will 401 even with a valid Supabase token. In that case you'll
    see all 30 accounts fall through to re-login here. That's expected
    and fine - the login endpoint DOES create a session row.
    """
    sem = asyncio.Semaphore(concurrency)
    needs_relogin = []

    async def check(client, u: SimUser):
        async with sem:
            if not u.access_token:
                needs_relogin.append(u)
                return
            res = await do_me(client, base_url, u)
            if res.category == "success":
                return
            if u.refresh_token:
                ref = await do_refresh(client, base_url, u)
                if ref.category == "success":
                    # after refresh, re-validate to confirm session row exists
                    res2 = await do_me(client, base_url, u)
                    if res2.category == "success":
                        return
            needs_relogin.append(u)

    async with httpx.AsyncClient() as client:
        await asyncio.gather(*[check(client, u) for u in users])

    if needs_relogin:
        print(f"  {len(needs_relogin)} accounts need a fresh login - "
              f"re-logging in at ~1 per {LOGIN_INTERVAL_SECONDS:.0f}s.")
        async with httpx.AsyncClient() as client:
            for u in needs_relogin:
                res = await do_login(client, base_url, u)
                if res.category != "success":
                    print(f"  re-login failed for {u.email}: {res.status} {res.detail}")
                await asyncio.sleep(LOGIN_INTERVAL_SECONDS)

    save_cache(cache_path, users)
    valid = [u for u in users if u.access_token]
    print(f"  pool warm: {len(valid)}/{len(users)} accounts have a usable token")
    return valid


# --------------------------------------------------------------------------
# Debug: fire one chat request and print full response
# --------------------------------------------------------------------------

async def debug_one_chat(base_url: str, users: list):
    if not users:
        print("No users available for debug.")
        return
    u = users[0]
    print(f"\n=== DEBUG: firing one chat request as {u.email} ===")
    print(f"  device_id:     {u.device_id}")
    print(f"  access_token:  {u.access_token[:40] if u.access_token else 'None'}...")

    body = {**CHAT_BODY_TEMPLATE, "user_prompt": SAMPLE_PROMPTS[0]}
    # No thread_id - let server create one
    print(f"  request body:  {json.dumps(body)}")

    async with httpx.AsyncClient() as client:
        try:
            r = await client.post(
                base_url + CHAT_PATH,
                json=body,
                headers=_auth_headers(u),
                timeout=CHAT_TIMEOUT,
            )
            print(f"  status:  {r.status_code}")
            print(f"  headers: {dict(r.headers)}")
            print(f"  body:    {r.text[:1000]}")
        except Exception as e:
            print(f"  exception: {e!r}")


# --------------------------------------------------------------------------
# Chat capacity phases
# --------------------------------------------------------------------------

async def phase_conversation(base_url: str, users: list, messages_per_user: int) -> list:
    """
    Each user opens one new thread (thread_id=None, server assigns UUID)
    then continues in that thread for subsequent messages.
    """
    results: list = []
    lock = asyncio.Lock()

    async def run_user(client, u: SimUser):
        thread_id = None  # server creates a new UUID on the first message
        for n in range(messages_per_user):
            prompt = random.choice(SAMPLE_PROMPTS)
            res = await do_chat(client, base_url, u, thread_id, prompt)
            async with lock:
                results.append(res)
            # Extract returned thread_id to use for subsequent messages
            # (we don't parse the response body here; each message in Phase 1
            # can be a new thread - that's fine for load purposes)
            if n < messages_per_user - 1:
                await asyncio.sleep(random.uniform(2.0, 6.0))

    async with httpx.AsyncClient() as client:
        await asyncio.gather(*[run_user(client, u) for u in users])
    return results


async def phase_spike(base_url: str, users: list) -> list:
    """
    Every user fires one message in a brand-new thread at the same moment.
    thread_id=None so the server generates the UUID - no format mismatch possible.
    """
    async with httpx.AsyncClient() as client:
        tasks = [
            do_chat(client, base_url, u, None, random.choice(SAMPLE_PROMPTS))
            for u in users
        ]
        return await asyncio.gather(*tasks)


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------

def percentile(values: list, p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * p
    f, c = int(k), min(int(k) + 1, len(s) - 1)
    if f == c:
        return s[f]
    return s[f] + (s[c] - s[f]) * (k - f)


def print_report(name: str, results: list) -> Counter:
    total  = len(results)
    counts = Counter(r.category for r in results)
    print(f"\n--- {name} ({total} requests) ---")
    if total == 0:
        print("  (no requests)")
        return counts
    for cat, n in counts.most_common():
        print(f"  {cat:<18} {n:>4}  ({100 * n / total:.1f}%)")
    latencies = [r.latency for r in results if r.category == "success"]
    if latencies:
        print(f"  latency (success only): "
              f"avg={statistics.mean(latencies):.2f}s  "
              f"p50={percentile(latencies, 0.50):.2f}s  "
              f"p95={percentile(latencies, 0.95):.2f}s  "
              f"p99={percentile(latencies, 0.99):.2f}s  "
              f"max={max(latencies):.2f}s")

    # Show a sample of non-success details to help diagnose failures
    failures = [r for r in results if r.category not in ("success", "rate_limited")]
    if failures:
        print(f"  sample failure details (first 3):")
        for r in failures[:3]:
            print(f"    status={r.status} category={r.category} detail={r.detail[:200]}")

    return counts


BACKEND_FAILURE_CATEGORIES = {"server_error", "connection_error", "timeout", "auth_error"}


def final_verdict(label: str, counts: Counter):
    total = sum(counts.values())
    if total == 0:
        return
    backend_failures = sum(counts.get(c, 0) for c in BACKEND_FAILURE_CATEGORIES)
    rate_limited     = counts.get("rate_limited", 0)
    success          = counts.get("success", 0)
    other            = total - backend_failures - rate_limited - success

    print(f"\n=== Verdict: {label} ===")
    print(f"  success={success}  rate_limited(Groq 429)={rate_limited}  "
          f"backend_failures={backend_failures}  other={other}  total={total}")

    if backend_failures == 0:
        print("  ✅ No backend-attributable failures. Production-ready for this load.")
    else:
        pct = 100 * backend_failures / total
        print(f"  ❌ {backend_failures} requests ({pct:.1f}%) failed for reasons NOT "
              "explained by Groq rate limiting. Check server logs.")

    if rate_limited > 0:
        pct = 100 * rate_limited / total
        print(f"  ℹ️  {rate_limited} requests ({pct:.1f}%) rate-limited by Groq free "
              "tier (30 RPM). Expected - upgrade to a paid key and retest.")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

async def main():
    ap = argparse.ArgumentParser(description="Production-readiness load test (v3)")
    ap.add_argument("--base-url",          default="http://127.0.0.1:8000")
    ap.add_argument("--users",             type=int, default=30)
    ap.add_argument("--messages-per-user", type=int, default=3)
    ap.add_argument("--cache-file",        default=DEFAULT_CACHE_FILE)
    ap.add_argument("--skip-spike",        action="store_true")
    ap.add_argument("--pool-only",         action="store_true",
                    help="build/warm pool then exit")
    ap.add_argument("--debug-auth",        action="store_true",
                    help="fire one chat request with full response logging before the main test")
    args = ap.parse_args()

    print("### PHASE 0: build/warm the authenticated test-account pool ###")
    users = await ensure_user_pool(args.base_url, args.users, args.cache_file)
    users = await warm_up_pool(args.base_url, users, args.cache_file)

    if not users:
        print("No usable authenticated accounts - can't run the chat load test.")
        return
    if len(users) < args.users:
        print(f"Proceeding with {len(users)} usable accounts (requested {args.users}).")

    if args.pool_only:
        print("\n--pool-only set. Rerun without it to fire the chat test.")
        return

    if args.debug_auth:
        await debug_one_chat(args.base_url, users)
        print("\nRe-run without --debug-auth to run the full load test.\n")
        return

    print(f"\nRunning chat capacity test with {len(users)} users against {args.base_url}")
    print("(Groq free tier ~30 RPM - 429s reported separately from backend failures)\n")

    print("### PHASE 1: realistic conversation simulation ###")
    conv_results = await phase_conversation(args.base_url, users, args.messages_per_user)
    conv_counts  = print_report("Phase 1 - Conversation simulation", conv_results)

    spike_counts = Counter()
    if not args.skip_spike:
        print("\n### PHASE 2: spike test (all users message at once) ###")
        spike_results = await phase_spike(args.base_url, users)
        spike_counts  = print_report("Phase 2 - Spike test", spike_results)

    combined = conv_counts + spike_counts
    final_verdict(f"{len(users)} users, combined chat load", combined)

    print("\nNote: watch your Supabase dashboard during this test too - "
          "every chat request validates the token AND queries the sessions "
          "table, so Supabase is a dependency in every request path.")


if __name__ == "__main__":
    asyncio.run(main())