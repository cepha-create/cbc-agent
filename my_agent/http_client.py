import httpx

_client: httpx.AsyncClient | None = None


def get_http_client() -> httpx.AsyncClient:
    if _client is None:
        raise RuntimeError(
            "HTTP client not initialized — "
            "call init_http_client() inside FastAPI lifespan before any requests."
        )
    return _client


async def init_http_client() -> None:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=30.0)


async def close_http_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None