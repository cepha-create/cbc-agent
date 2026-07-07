import os
from dotenv import load_dotenv
load_dotenv()

def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")

class Settings:
    MCP_URL: str = os.environ.get("MCP_URL", "http://127.0.0.1:8001/mcp")
    MCP_HOST: str = os.environ.get("MCP_HOST", "0.0.0.0")
    MCP_PORT: int = int(os.environ.get("MCP_PORT", "8001"))
    API_HOST: str = os.environ.get("API_HOST", "0.0.0.0")
    API_PORT: int = int(os.environ.get("API_PORT", "8000"))
    API_RELOAD: bool = _env_bool("API_RELOAD", default=False)
    API_WORKERS: int = int(os.environ.get("API_WORKERS", "1"))
    DATABASE_URL: str = os.environ.get("DATABASE_URL", "")
    SUPABASE_URL: str = os.environ.get("SUPABASE_URL", "")
    SUPABASE_KEY: str = os.environ.get("SUPABASE_KEY", "")
    OPENROUTER_API_KEY: str = os.environ.get("OPENROUTER_API_KEY", "")

    # ── Postgres connection pool ────────────────────────────────────────────
    # Conservative default to stay under Neon free-tier connection caps.
    # Bump this once you upgrade Neon — no code change needed elsewhere.
    DB_POOL_MAX_SIZE: int = int(os.environ.get("DB_POOL_MAX_SIZE", "5"))

    # ── IntaSend ──────────────────────────────────────────────────────────────
    INTASEND_API_KEY: str      = os.environ.get("INTASEND_API_KEY", "")
    INTASEND_BASE_URL: str     = os.environ.get("INTASEND_BASE_URL", "https://sandbox.intasend.com")
    INTASEND_CALLBACK_URL: str = os.environ.get("INTASEND_CALLBACK_URL", "")
    MPESA_AMOUNT: int          = int(os.environ.get("MPESA_AMOUNT", "1"))

    # The secret string you set in IntaSend's dashboard "Challenge" field
    # when registering the webhook. IntaSend echoes it back in every
    # callback payload as body["challenge"] — used to verify a callback
    # actually came from IntaSend and not a forged request.
    INTASEND_WEBHOOK_CHALLENGE: str = os.environ.get("INTASEND_WEBHOOK_CHALLENGE", "")

settings = Settings()

def validate_mpesa_config() -> None:
    warnings = []
    if not settings.INTASEND_API_KEY:
        warnings.append("INTASEND_API_KEY")
    if not settings.INTASEND_CALLBACK_URL:
        warnings.append("INTASEND_CALLBACK_URL")
    if not settings.INTASEND_WEBHOOK_CHALLENGE:
        warnings.append("INTASEND_WEBHOOK_CHALLENGE")
    if warnings:
        print(f"⚠️  WARNING: Missing IntaSend config vars: {', '.join(warnings)} — payments will fail")