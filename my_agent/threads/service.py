from fastapi import HTTPException
from my_agent.auth.supabase_client import supabase


def create_thread(user_id: str, name: str = "New Chat", thread_id: str | None = None):
    """
    Creates a new thread record mapped to the user.
    If thread_id is provided, it's used as the row's id (so it can match a
    LangGraph checkpointer thread_id generated up front). Otherwise Supabase
    auto-generates one via gen_random_uuid().
    """
    payload = {"user_id": user_id, "name": name}
    if thread_id is not None:
        payload["id"] = thread_id

    res = supabase.table("threads").insert(payload).execute()
    return res.data[0]


def verify_thread_access(user_id: str, thread_id: str):
    """Ensures the thread belongs to the current user."""
    res = supabase.table("threads") \
        .select("id") \
        .eq("id", thread_id) \
        .eq("user_id", user_id) \
        .execute()

    if not res.data:
        raise HTTPException(status_code=403, detail="Access denied to this thread")


def get_user_threads(user_id: str):
    """Returns all threads for a user, newest first."""
    res = supabase.table("threads") \
        .select("id, name, created_at, grade, subject, mode") \
        .eq("user_id", user_id) \
        .order("created_at", desc=True) \
        .execute()
    return res.data


def update_thread_name(thread_id: str, name: str, grade: str, subject: str, mode: str):
    """Updates thread name and saves dropdown state on first message."""
    supabase.table("threads") \
        .update({"name": name, "grade": grade, "subject": subject, "mode": mode}) \
        .eq("id", thread_id) \
        .execute()


def save_message(
    thread_id: str,
    user_id: str,
    user_prompt: str,
    answer: str | None,
    image_payload: str | None,
    mode: str | None,
    intent: str | None,
):
    """Saves a single conversation turn to the messages table."""
    supabase.table("messages").insert({
        "thread_id":     thread_id,
        "user_id":       user_id,
        "user_prompt":   user_prompt,
        "answer":        answer,
        "image_payload": image_payload,
        "mode":          mode,
        "intent":        intent,
    }).execute()


def get_thread_messages(thread_id: str, user_id: str):
    """Returns all messages for a thread, oldest first."""
    verify_thread_access(user_id, thread_id)

    res = supabase.table("messages") \
        .select("id, user_prompt, answer, image_payload, mode, intent, created_at") \
        .eq("thread_id", thread_id) \
        .order("created_at", desc=False) \
        .execute()
    return res.data


def is_first_message(thread_id: str) -> bool:
    """Returns True if no messages exist for this thread yet."""
    res = supabase.table("messages") \
        .select("id") \
        .eq("thread_id", thread_id) \
        .limit(1) \
        .execute()
    return len(res.data) == 0


def delete_thread(thread_id: str, user_id: str):
    """Deletes a thread and all its messages (cascade handles messages)."""
    verify_thread_access(user_id, thread_id)
    supabase.table("threads").delete().eq("id", thread_id).execute()