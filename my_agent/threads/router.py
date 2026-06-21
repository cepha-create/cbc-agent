from fastapi import APIRouter, Depends
from my_agent.auth.dependencies import get_active_session
from my_agent.threads.service import (
    create_thread,
    get_user_threads,
    get_thread_messages,
)

router = APIRouter(prefix="/api/v1/threads")


@router.post("")
async def start_thread(session: dict = Depends(get_active_session)):
    """Create a new thread for the current user."""
    user_id = session["user_id"]
    return create_thread(user_id)


@router.get("")
async def list_threads(session: dict = Depends(get_active_session)):
    """List all threads for the current user, newest first."""
    user_id = session["user_id"]
    return get_user_threads(user_id)


@router.get("/{thread_id}/messages")
async def list_messages(thread_id: str, session: dict = Depends(get_active_session)):
    """Get all messages for a thread."""
    user_id = session["user_id"]
    return get_thread_messages(thread_id, user_id)


@router.delete("/{thread_id}")
async def remove_thread(thread_id: str, session: dict = Depends(get_active_session)):
    """Delete a thread and all its messages."""
    from my_agent.threads.service import delete_thread
    user_id = session["user_id"]
    delete_thread(thread_id, user_id)
    return {"message": "Thread deleted"}