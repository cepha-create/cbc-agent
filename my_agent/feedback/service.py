import asyncio
import os
from uuid import uuid4
from fastapi import HTTPException
import my_agent.auth.supabase_client as _sb_module


def _db():
    """Get async Supabase client"""
    client = _sb_module.async_supabase
    if client is None:
        raise RuntimeError(
            "async_supabase is None — make sure init_async_client() "
            "is called inside the FastAPI lifespan before any requests."
        )
    return client


async def save_feedback(
    user_id: str | None,
    email: str,
    message: str,
    screenshot_urls: list[str] | None = None,
) -> dict:
    """Save feedback to Supabase with RLS enforcement"""
    
    payload = {
        "user_id": user_id,
        "email": email,
        "message": message,
        "screenshot_urls": screenshot_urls or [],
        "status": "open",
    }
    
    res = await _db().table("feedback").insert(payload).execute()
    
    if not res.data:
        raise HTTPException(status_code=500, detail="Failed to save feedback")
    
    return res.data[0]


async def upload_screenshot_to_storage(
    file_content: bytes,
    file_name: str,
    user_id: str | None,
) -> str:
    """Upload screenshot to Supabase Storage and return public URL"""
    
    # Generate unique path
    ext = file_name.split(".")[-1] if "." in file_name else "png"
    unique_id = str(uuid4())
    user_folder = user_id if user_id else "anonymous"
    storage_path = f"feedback/{user_folder}/{unique_id}.{ext}"
    
    # Upload sync operation in thread pool to avoid blocking
    def _upload():
        supabase_admin = _sb_module.supabase_admin
        supabase_admin.storage.from_("feedback_screenshots").upload(
            path=storage_path,
            file=file_content,
            file_options={"content-type": f"image/{ext}"},
        )
        
        # get_public_url() returns the URL string directly in current
        # supabase-py versions (not a dict like {"publicUrl": ...}).
        public_url = supabase_admin.storage.from_("feedback_screenshots").get_public_url(storage_path)
        return public_url
    
    try:
        public_url = await asyncio.to_thread(_upload)
        return public_url
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"File upload failed: {str(e)}")