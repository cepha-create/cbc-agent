from typing import List, Optional, Dict, Any
from my_agent.utils.db import db
import random
import traceback

async def retrieve_textbook(query: str, subject: str, grade: str) -> list:
    search_filter = {
        "subject": subject,
        "grade": grade
    }
    try:
        docs = await db.vector_store.asimilarity_search(
            query=query,
            k=3,
            filter=search_filter
        )
        return [
            {
                'content': doc.page_content,
                'img_id': doc.metadata.get('img_id'),
                'grade': doc.metadata.get('grade'),
                'subject': doc.metadata.get('subject')
            }
            for doc in docs
        ]
    except Exception as e:
        print(f"❌ Async Search Error: {type(e).__name__}: {e}")
        print(f"❌ Full traceback:\n{traceback.format_exc()}")
        return []


async def get_textbook_img(documents: list) -> Optional[dict]:
    """
    Returns the img_id of the top document so the frontend can construct
    a public Supabase Storage URL directly — no server-side image download
    needed since the bucket is public.

    Previously this fetched the raw bytes and returned base64, which:
      1. Blocked the event loop (sync Supabase Storage SDK call)
      2. Stored large base64 strings in the messages table
      3. Made every thread load transfer the full image bytes

    Now we just pass the img_id through and let the frontend build:
      {SUPABASE_URL}/storage/v1/object/public/images/{img_id}.jpg
    """
    if not documents:
        return None
    top_doc = documents[0]
    img_id = top_doc.get('img_id')
    if not img_id:
        return None
    return {'img_id': img_id}


async def pick_textbook_fact(query: str, subject: str, grade: str, mastered_hashes: List[str]) -> Optional[Dict[str, Any]]:
    search_filter = {
        "subject": subject,
        "grade": grade
    }
    try:
        docs = await db.vector_store.asimilarity_search(
            query=query,
            k=5,
            filter=search_filter
        )
        if not docs:
            return None

        # Filter out mastered
        if mastered_hashes:
            docs = [d for d in docs if d.metadata.get('img_id') not in mastered_hashes]

        if not docs:
            return None

        selected_doc = random.choice(docs)
        return {
            "content": selected_doc.page_content,
            "img_id": selected_doc.metadata.get("img_id")
        }
    except Exception as e:
        print(f"❌ Fact Retrieval Error: {e}")
        return None