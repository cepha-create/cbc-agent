from psycopg_pool import AsyncConnectionPool
from my_agent.config import settings


_pool: AsyncConnectionPool | None = None


async def get_pool() -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        _pool = AsyncConnectionPool(
            conninfo=settings.DATABASE_URL,
            min_size=1,
            max_size=20,
            max_idle=240,        # close connections idle for 5 minutes
            reconnect_timeout=30,
            kwargs={
                "autocommit": True,          # required for langgraph
                "keepalives": 1,             # enable TCP keepalives
                "keepalives_idle": 60,       # send keepalive after 60s idle
                "keepalives_interval": 10,   # retry every 10s
                "keepalives_count": 5,       # drop after 5 failed keepalives
            },
            open=False,
        )
        await _pool.open()
    return _pool


async def close_pool():
    global _pool
    if _pool:
        await _pool.close()
        _pool = None


async def ping_pool() -> None:
    """Lightweight SELECT 1 to keep Neon connections alive and prevent SSL timeouts."""
    global _pool
    if _pool:
        async with _pool.connection() as conn:
            await conn.execute("SELECT 1")