from psycopg_pool import AsyncConnectionPool
from my_agent.config import settings


_pool: AsyncConnectionPool | None = None


async def get_pool() -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        _pool = AsyncConnectionPool(
            conninfo=settings.DATABASE_URL,
            min_size=1,
            # Conservative default for Neon free tier's connection cap.
            # Override via DB_POOL_MAX_SIZE env var once you upgrade.
            max_size=settings.DB_POOL_MAX_SIZE,
            max_idle=240,        # close connections idle for 4 minutes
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


async def evict_old_checkpoints(keep_last: int = 4) -> None:
    """
    Keeps only the most recent `keep_last` checkpoints per (thread_id, checkpoint_ns).

    checkpoint_id is a ULID-style string, so DESC lexical ordering == most recent first.
    This matches your actual Neon schema:
      - checkpoints:        PK (thread_id, checkpoint_ns, checkpoint_id)
      - checkpoint_writes:  PK (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
      - checkpoint_blobs:   PK (thread_id, checkpoint_ns, channel, version)
                            NOT keyed by checkpoint_id — cleaned up separately
                            below by checking which (channel, version) pairs are
                            still referenced by any surviving checkpoint's
                            channel_versions map.

    Run this on a non-prod copy of your DB first to confirm row counts before
    trusting it in the background loop — table/column names can vary slightly
    across langgraph-checkpoint-postgres versions.
    """
    global _pool
    if not _pool:
        return

    async with _pool.connection() as conn:
        # 1. Trim checkpoint_writes — depends on checkpoints surviving, so do first
        await conn.execute(
            """
            DELETE FROM checkpoint_writes
            WHERE (thread_id, checkpoint_ns, checkpoint_id) IN (
                SELECT thread_id, checkpoint_ns, checkpoint_id FROM (
                    SELECT thread_id, checkpoint_ns, checkpoint_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY thread_id, checkpoint_ns
                               ORDER BY checkpoint_id DESC
                           ) AS rn
                    FROM checkpoints
                ) ranked
                WHERE rn > %s
            )
            """,
            (keep_last,),
        )

        # 2. Trim checkpoints themselves
        await conn.execute(
            """
            DELETE FROM checkpoints
            WHERE (thread_id, checkpoint_ns, checkpoint_id) IN (
                SELECT thread_id, checkpoint_ns, checkpoint_id FROM (
                    SELECT thread_id, checkpoint_ns, checkpoint_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY thread_id, checkpoint_ns
                               ORDER BY checkpoint_id DESC
                           ) AS rn
                    FROM checkpoints
                ) ranked
                WHERE rn > %s
            )
            """,
            (keep_last,),
        )

        # 3. Trim checkpoint_blobs — these aren't tied to checkpoint_id, so we
        # remove any blob whose (thread_id, checkpoint_ns, channel, version)
        # is no longer referenced by ANY surviving checkpoint's channel_versions.
        await conn.execute(
            """
            DELETE FROM checkpoint_blobs cb
            WHERE NOT EXISTS (
                SELECT 1 FROM checkpoints c
                WHERE c.thread_id = cb.thread_id
                  AND c.checkpoint_ns = cb.checkpoint_ns
                  AND c.checkpoint -> 'channel_versions' ->> cb.channel = cb.version
            )
            """
        )