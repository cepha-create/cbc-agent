import hashlib
import base64
import httpx
import asyncio

from my_agent.config import settings
from my_agent.utils.llm import llm_client
import my_agent.auth.supabase_client as _sb_module


def _db():
    client = _sb_module.async_supabase
    if client is None:
        raise RuntimeError("async_supabase is None — check lifespan init.")
    return client


async def _condense_to_topic_key(context_text: str, subject: str, grade: str) -> str:
    """
    Turns retrieved textbook text into a short, normalized topic phrase
    (e.g. 'volume of a sphere formula') for cache-keying and as the basis
    of the image prompt. Deliberately NOT a copy of the source text —
    just enough to describe *what concept* needs illustrating.
    """
    prompt = (
        f"In 5-8 words, name the single core math/science concept being "
        f"taught in this {subject} ({grade}) passage. Reply with ONLY the "
        f"short concept phrase, nothing else.\n\nPassage:\n{context_text[:800]}"
    )
    result = await llm_client.bind(max_completion_tokens=30).ainvoke(prompt)
    topic = str(result.content if hasattr(result, "content") else result).strip().strip('"')
    return topic.lower()


async def _call_image_gen(prompt: str) -> bytes | None:
    """Calls Nano Banana 2 Lite via OpenRouter for original illustration generation."""
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": "google/gemini-3.1-flash-lite-image",
                "messages": [{"role": "user", "content": prompt}],
                "modalities": ["image", "text"],
            },
        )
        response.raise_for_status()
        data = response.json()

    message = data["choices"][0]["message"]
    images = message.get("images", [])
    if not images:
        return None

    image_url = images[0]["image_url"]["url"]  # data:image/png;base64,....
    if not image_url.startswith("data:"):
        return None

    b64_data = image_url.split(",", 1)[1]
    return base64.b64decode(b64_data)


async def generate_original_illustration(
    context_text: str,
    subject: str,
    grade: str,
) -> str | None:
    """
    Generates a fresh, original illustration for a concept — never derived
    from or resembling the source textbook's actual page layout/artwork.
    Caches aggressively by topic to control image-gen costs.
    Returns an img_id (storage object key) or None on failure.
    """
    if not context_text:
        return None

    try:
        topic_key = await _condense_to_topic_key(context_text, subject, grade)
    except Exception as e:
        print(f"⚠️ Topic condensation failed: {e}")
        return None

    cache_id = hashlib.sha256(f"{subject}:{grade}:{topic_key}".encode()).hexdigest()

    # 1. Check cache first
    try:
        existing = await _db().table("generated_illustrations") \
            .select("img_id").eq("id", cache_id).execute()
        if existing.data:
            return existing.data[0]["img_id"]
    except Exception as e:
        print(f"⚠️ Cache lookup failed, proceeding to generate: {e}")

    # 2. Generate a NEW, original illustration
    image_prompt = (
        f"A clean, simple, original educational diagram for {grade} students "
        f"illustrating: {topic_key}. Minimalist textbook-illustration style, "
        f"clear labels, no text watermarks, no logos. Do not reference or "
        f"replicate any specific existing textbook's layout."
    )

    try:
        img_bytes = await _call_image_gen(image_prompt)
        if not img_bytes:
            return None
    except Exception as e:
        print(f"⚠️ Image generation failed: {e}")
        return None

    # 3. Upload to the PUBLIC generated_images bucket (never the original scans bucket)
    # supabase_admin is a sync client — offload to a thread so we don't block the event loop.
    try:
        await asyncio.to_thread(
            lambda: _sb_module.supabase_admin.storage.from_("generated_images").upload(
                path=f"{cache_id}.jpg",
                file=img_bytes,
                file_options={"content-type": "image/jpeg"},
            )
        )
    except Exception as e:
        if "already exists" not in str(e).lower():
            print(f"⚠️ Generated image upload failed: {e}")
            return None

    # 4. Write cache row
    try:
        await _db().table("generated_illustrations").insert({
            "id": cache_id,
            "img_id": cache_id,
            "subject": subject,
            "grade": grade,
            "topic_key": topic_key,
        }).execute()
    except Exception as e:
        print(f"⚠️ Cache write failed (non-fatal): {e}")

    return cache_id