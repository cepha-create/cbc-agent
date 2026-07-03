import asyncio
import sys
import time
import uuid
from my_agent.agent import get_graph, get_checkpointer
from fastapi import FastAPI, Depends, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from my_agent.config import settings, validate_mpesa_config
from contextlib import asynccontextmanager
from my_agent.database import get_pool, close_pool, ping_pool, evict_old_checkpoints
from my_agent.http_client import init_http_client, close_http_client
from my_agent.auth.router import router as auth_router
from my_agent.threads.router import router as threads_router
from my_agent.subscription.router import router as subscription_router
from my_agent.feedback.router import router as feedback_router
from my_agent.auth.dependencies import get_active_session
from my_agent.auth.supabase_client import init_async_client
from my_agent.limiter import limiter
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from my_agent.threads.service import (
    create_thread,
    verify_and_check_first,
    save_message,
    update_thread_name,
)
from my_agent.subscription.mpesa_service import (
    check_and_enforce_limit,
    increment_question_count,
)


def log_stage(stage: str, start: float | None = None) -> float:
    now = time.perf_counter()
    if start is None:
        print(f"⏳ {stage}")
        return now
    elapsed = now - start
    print(f"⏳ {stage} ({elapsed:.2f}s)")
    return now


def log_event_loop_info() -> None:
    policy = asyncio.get_event_loop_policy()
    loop = None
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        pass
    print("🔧 Event loop policy:", policy.__class__.__name__)
    print("🔧 Active loop:", loop.__class__.__name__ if loop is not None else "None")
    if sys.platform == "win32":
        print("🔧 Windows selector policy enforced")


class StudentRequest(BaseModel):
    user_prompt: str
    thread_id: str | None = None
    mode: str
    grade: str
    subject: str


async def _db_keepalive_loop() -> None:
    """Ping Neon every 3.5 minutes to prevent SSL connection timeouts."""
    while True:
        await asyncio.sleep(210)
        try:
            await ping_pool()
        except Exception as e:
            print(f"⚠️ DB keepalive ping failed: {e}")


async def _checkpoint_eviction_loop() -> None:
    """Trims old LangGraph checkpoints every 6 hours to bound table growth."""
    while True:
        await asyncio.sleep(6 * 60 * 60)
        try:
            await evict_old_checkpoints(keep_last=4)
            print("🧹 Checkpoint eviction completed")
        except Exception as e:
            print(f"⚠️ Checkpoint eviction failed: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    startup_start = log_stage("Starting app lifespan")

    await init_async_client()
    log_stage("Async Supabase client ready", startup_start)

    # FIX #12: shared httpx client initialized once here — reused across all
    # auth/dependency requests instead of creating a new client per request.
    await init_http_client()
    log_stage("Shared HTTP client ready", startup_start)

    pool = await get_pool()
    log_stage("Postgres pool opened", startup_start)

    checkpointer = get_checkpointer(pool)
    await checkpointer.setup()
    log_stage("Checkpointer setup completed", startup_start)

    app.state.graph = await get_graph(checkpointer)
    log_stage("Graph compiled and loaded", startup_start)

    print("✅ Postgres checkpointer and Graph ready")
    validate_mpesa_config()

    keepalive_task = asyncio.create_task(_db_keepalive_loop())
    eviction_task = asyncio.create_task(_checkpoint_eviction_loop())
    log_stage("DB keepalive + checkpoint eviction loops started", startup_start)

    yield

    # Clean shutdown
    keepalive_task.cancel()
    eviction_task.cancel()
    try:
        await keepalive_task
    except asyncio.CancelledError:
        pass
    try:
        await eviction_task
    except asyncio.CancelledError:
        pass

    await close_http_client()
    await close_pool()
    log_stage("HTTP client and database pool closed", startup_start)
    print("🗄️ Database pool closed")


app = FastAPI(lifespan=lifespan)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
      "http://localhost:5173",
      "https://mwalimumkononi.vercel.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(threads_router)
app.include_router(subscription_router)
app.include_router(feedback_router)


def get_graph_dependency(request: Request):
    return request.app.state.graph


@app.post("/api/v1/chat")
@limiter.limit("10/minute")
async def execute_agent_turn(
    request: Request,
    payload: StudentRequest,
    graph=Depends(get_graph_dependency),
    session: dict = Depends(get_active_session),
):
    user_id = session["user_id"]

    # --- 1. Rate / subscription check -------------------------------------
    try:
        await check_and_enforce_limit(user_id)
    except ValueError as e:
        if str(e) == "free_limit_reached":
            raise HTTPException(status_code=402, detail="free_limit_reached")
        raise

    # --- 2. Thread resolution ---------------------------------------------
    is_new_thread = payload.thread_id is None

    if is_new_thread:
        working_thread_id = str(uuid.uuid4())
        first = True
    else:
        first = await verify_and_check_first(user_id, payload.thread_id)
        working_thread_id = payload.thread_id

    # --- 3. LangGraph invocation ------------------------------------------
    graph_inputs = {
        "question": payload.user_prompt,
        "mode":     payload.mode,
        "grade":    payload.grade,
        "subject":  payload.subject,
    }

    config = {"configurable": {"thread_id": working_thread_id}}

    try:
        final_state = await graph.ainvoke(graph_inputs, config=config)
    except HTTPException:
        raise
    except Exception as e:
        print(f"⚠️ Graph invocation failed: {e}")
        raise HTTPException(
            status_code=500,
            detail="Something went wrong generating a response. Please try again.",
        )

    if "messages" in final_state and final_state["messages"]:
        print("DEBUG: Last message content:", final_state["messages"][-1].content)

    answer    = final_state.get("answer")
    mode      = final_state.get("mode")
    intent    = final_state.get("intent")

    # FIX #15: image_payload now carries only img_id (a short string), not
    # base64. decider_node returns {"content": ..., "img_id": ...}.
    # We extract just the img_id and store/return that — the frontend
    # constructs the full public Storage URL itself.
    raw_image = final_state.get("image_payload")
    image_payload = (
        raw_image.get("img_id") if isinstance(raw_image, dict) else None
    )

    # --- 4. Persist thread + message --------------------------------------
    if is_new_thread:
        await create_thread(user_id, name=payload.user_prompt[:60], thread_id=working_thread_id)

    if first:
        await update_thread_name(
            thread_id=working_thread_id,
            name=payload.user_prompt[:60],
            grade=payload.grade,
            subject=payload.subject,
            mode=payload.mode,
        )

    await asyncio.gather(
        save_message(
            thread_id=working_thread_id,
            user_id=user_id,
            user_prompt=payload.user_prompt,
            answer=answer,
            image_payload=image_payload,
            mode=mode,
            intent=intent,
        ),
        increment_question_count(user_id),
    )

    return {
        "thread_id":     working_thread_id,
        "mode":          mode,
        "intent":        intent,
        "answer":        answer,
        "image_payload": image_payload,  # img_id or None
    }


async def serve() -> None:
    import uvicorn
    config = uvicorn.Config(
        app,
        host=settings.API_HOST,
        port=settings.API_PORT,
        reload=settings.API_RELOAD,
        workers=settings.API_WORKERS if not settings.API_RELOAD else 1,
        loop="asyncio",
    )
    server = uvicorn.Server(config)
    await server.serve()


if __name__ == "__main__":
    if sys.platform == "win32":
        selector_policy = asyncio.WindowsSelectorEventLoopPolicy()
        asyncio.set_event_loop_policy(selector_policy)
        loop = selector_policy.new_event_loop()
        asyncio.set_event_loop(loop)
        print("🔧 Forced WindowsSelectorEventLoopPolicy for startup")
        log_event_loop_info()
        loop.run_until_complete(serve())
    else:
        log_event_loop_info()
        asyncio.run(serve())