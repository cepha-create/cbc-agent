from typing import List, Optional, Dict, Any
from my_agent.utils.db import db
import base64
import asyncio
import random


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
        print(f"❌ Async Search Error: {e}")
        return []


async def get_textbook_img(documents: list) -> Optional[dict]:
    if not documents:
        return None
    top_doc = documents[0]
    img_id = top_doc.get('img_id')
    if not img_id:
        return None
    try:
        # FIX: db.supabase.storage is the SYNC Supabase client — calling it
        # directly inside this async function blocks the entire event loop
        # for the duration of the download, stalling every other concurrent
        # request (auth, chat, payments) on the same process. Wrapping in
        # asyncio.to_thread runs it on a worker thread instead, keeping the
        # event loop free. No change to behavior or return value — same
        # bytes come back, just without blocking everyone else.
        res = await asyncio.to_thread(
            db.supabase.storage.from_("images").download, f"{img_id}.jpg"
        )
        if res:
            img_string = base64.b64encode(res).decode('utf-8')
            return {'img': img_string}
    except Exception as e:
        print(f"❌ Image fetch error: {e}")
    return None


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