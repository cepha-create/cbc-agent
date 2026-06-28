from supabase import create_client, Client, acreate_client
from my_agent.config import settings

SUPABASE_URL = settings.SUPABASE_URL
SUPABASE_KEY = settings.SUPABASE_KEY 


# ── Sync client ───────────────────────────────────────────────────────────────
# Kept for auth helpers and any code not yet migrated to async.
supabase: Client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

# ── Async client ──────────────────────────────────────────────────────────────
# Populated once at startup by calling init_async_client() inside lifespan.
# Uses httpx.AsyncClient under the hood — true async I/O, no thread pool needed.
async_supabase = None


async def init_async_client() -> None:
    """
    Must be called once inside the FastAPI lifespan before any requests arrive.
    Safe to call multiple times — subsequent calls are no-ops.
    """
    global async_supabase
    if async_supabase is None:
        async_supabase = await acreate_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
