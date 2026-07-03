from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from typing import Optional
from my_agent.auth.dependencies import get_active_session
from my_agent.feedback.service import save_feedback, upload_screenshot_to_storage

router = APIRouter(prefix="/api/v1/feedback")


@router.post("")
async def submit_feedback(
    email: str = Form(...),
    message: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    session: dict = Depends(get_active_session),
):
    """
    Submit feedback with optional screenshots.
    Requires authentication (from get_active_session).
    """
    
    user_id = session.get("user_id")
    
    # Validate input
    if not email.strip():
        raise HTTPException(status_code=400, detail="Email is required")
    if not message.strip():
        raise HTTPException(status_code=400, detail="Message is required")
    
    # Upload screenshots
    screenshot_urls = []
    try:
        for file in files:
            # Validate file
            if not file.filename:
                continue
            
            # Read file content
            content = await file.read()
            if len(content) > 5 * 1024 * 1024:  # 5MB limit
                raise HTTPException(status_code=413, detail=f"File {file.filename} exceeds 5MB limit")
            
            # Upload to storage
            public_url = await upload_screenshot_to_storage(
                file_content=content,
                file_name=file.filename,
                user_id=user_id,
            )
            screenshot_urls.append(public_url)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"File processing failed: {str(e)}")
    
    # Save feedback to database
    try:
        result = await save_feedback(
            user_id=user_id,
            email=email.strip(),
            message=message.strip(),
            screenshot_urls=screenshot_urls if screenshot_urls else None,
        )
        return {
            "id": result["id"],
            "message": "Thank you for your feedback! We'll review it soon.",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save feedback: {str(e)}")
