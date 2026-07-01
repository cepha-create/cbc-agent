from supabase import create_client, Client, acreate_client
from my_agent.config import settings

SUPABASE_URL = settings.SUPABASE_URL
SUPABASE_KEY = settings.SUPABASE_KEY

# Auth client for sign-up / sign-in / token flows
supabase_auth: Client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

# Admin client for DB writes that must bypass RLS
supabase_admin: Client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

# Backward-compatible alias
supabase: Client = supabase_auth

async_supabase = None

async def init_async_client() -> None:
    global async_supabase
    if async_supabase is None:
        async_supabase = await acreate_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
