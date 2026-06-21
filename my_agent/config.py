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

    # ── M-Pesa / Daraja ───────────────────────────────────────────────────────
    MPESA_CONSUMER_KEY: str    = os.environ.get("MPESA_CONSUMER_KEY", "")
    MPESA_CONSUMER_SECRET: str = os.environ.get("MPESA_CONSUMER_SECRET", "")
    MPESA_SHORTCODE: str       = os.environ.get("MPESA_SHORTCODE", "174379")
    MPESA_PASSKEY: str         = os.environ.get("MPESA_PASSKEY", "bfb279f9aa9bdbcf158e97dd71a467cd2e0c893059b10f78e6b72ada1ed2c919")
    MPESA_CALLBACK_URL: str    = os.environ.get("MPESA_CALLBACK_URL", "")
    MPESA_BASE_URL: str        = os.environ.get("MPESA_BASE_URL", "https://sandbox.safaricom.co.ke")
    # Fix #5: set to 1 for sandbox testing, 1000 in production .env
    MPESA_AMOUNT: int          = int(os.environ.get("MPESA_AMOUNT", "1"))

settings = Settings()

# Fix #6 — warn on startup if critical M-Pesa config is missing
def validate_mpesa_config() -> None:
    warnings = []
    if not settings.MPESA_CONSUMER_KEY:
        warnings.append("MPESA_CONSUMER_KEY")
    if not settings.MPESA_CONSUMER_SECRET:
        warnings.append("MPESA_CONSUMER_SECRET")
    if not settings.MPESA_CALLBACK_URL:
        warnings.append("MPESA_CALLBACK_URL")
    if warnings:
        print(f"⚠️  WARNING: Missing M-Pesa config vars: {', '.join(warnings)} — payments will fail")