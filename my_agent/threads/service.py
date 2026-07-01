import asyncio
from fastapi import HTTPException
import my_agent.auth.supabase_client as _sb_module
from my_agent.database import get_pool


def _db():
    client = _sb_module.async_supabase
    if client is None:
        raise RuntimeError(
            "async_supabase is None — make sure init_async_client() "
            "is called inside the FastAPI lifespan before any requests."
        )
    return client


async def create_thread(user_id: str, name: str = "New Chat", thread_id: str | None = None):
    payload = {"user_id": user_id, "name": name}
    if thread_id is not None:
        payload["id"] = thread_id
    res = await _db().table("threads").insert(payload).execute()
    return res.data[0]


async def verify_thread_access(user_id: str, thread_id: str) -> None:
    res = await (
        _db().table("threads")
        .select("id")
        .eq("id", thread_id)
        .eq("user_id", user_id)
        .execute()
    )
    if not res.data:
        raise HTTPException(status_code=403, detail="Access denied to this thread")


async def verify_and_check_first(user_id: str, thread_id: str) -> bool:
    thread_task = (
        _db().table("threads")
        .select("id")
        .eq("id", thread_id)
        .eq("user_id", user_id)
        .execute()
    )
    msg_task = (
        _db().table("messages")
        .select("id")
        .eq("thread_id", thread_id)
        .limit(1)
        .execute()
    )
    thread_res, msg_res = await asyncio.gather(thread_task, msg_task)

    if not thread_res.data:
        raise HTTPException(status_code=403, detail="Access denied to this thread")

    return len(msg_res.data) == 0


async def get_user_threads(user_id: str):
    res = await (
        _db().table("threads")
        .select("id, name, created_at, grade, subject, mode")
        .eq("user_id", user_id)
        .order("created_at", desc=True)
        .execute()
    )
    return res.data


async def update_thread_name(
    thread_id: str, name: str, grade: str, subject: str, mode: str
) -> None:
    await (
        _db().table("threads")
        .update({"name": name, "grade": grade, "subject": subject, "mode": mode})
        .eq("id", thread_id)
        .execute()
    )


async def save_message(
    thread_id: str,
    user_id: str,
    user_prompt: str,
    answer: str | None,
    image_payload: str | None,
    mode: str | None,
    intent: str | None,
) -> None:
    await _db().table("messages").insert({
        "thread_id":     thread_id,
        "user_id":       user_id,
        "user_prompt":   user_prompt,
        "answer":        answer,
        "image_payload": image_payload,  # now stores img_id only, not base64
        "mode":          mode,
        "intent":        intent,
    }).execute()


async def get_thread_messages(thread_id: str, user_id: str):
    await verify_thread_access(user_id, thread_id)
    res = await (
        _db().table("messages")
        .select("id, user_prompt, answer, image_payload, mode, intent, created_at")
        .eq("thread_id", thread_id)
        .order("created_at", desc=False)
        .execute()
    )
    return res.data


async def is_first_message(thread_id: str) -> bool:
    res = await (
        _db().table("messages")
        .select("id")
        .eq("thread_id", thread_id)
        .limit(1)
        .execute()
    )
    return len(res.data) == 0


async def delete_thread(thread_id: str, user_id: str) -> None:
    await verify_thread_access(user_id, thread_id)

    # Delete the thread — messages cascade automatically via ON DELETE CASCADE
    # on the messages.thread_id FK. LangGraph checkpoint tables have no FK
    # to threads (they reference thread_id as plain text in Neon), so we
    # clean those up explicitly before deleting the thread row.
    #
    # FIX #13: checkpoint rows previously orphaned on thread delete, causing
    # unbounded growth in Neon independently of the 6-hour eviction loop.
    pool = await get_pool()
    async with pool.connection() as conn:
        # Delete in dependency order: writes and blobs first, then checkpoints
        await conn.execute(
            "DELETE FROM checkpoint_writes WHERE thread_id = %s", (thread_id,)
        )
        await conn.execute(
            "DELETE FROM checkpoint_blobs WHERE thread_id = %s", (thread_id,)
        )
        await conn.execute(
            "DELETE FROM checkpoints WHERE thread_id = %s", (thread_id,)
        )

    # Delete the thread itself (cascades to messages)
    await _db().table("threads").delete().eq("id", thread_id).execute()