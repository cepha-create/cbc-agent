import asyncio
from my_agent.utils.db import db

async def test():
    # Test 1: no filter at all
    docs = await db.vector_store.asimilarity_search(
        query="what is diffusion", k=3, filter={}
    )
    print(f"NO FILTER: {len(docs)} results")
    for d in docs:
        print(" metadata:", d.metadata)

    # Test 2: with the filter you're actually using
    docs2 = await db.vector_store.asimilarity_search(
        query="what is diffusion", k=3,
        filter={"subject": "science", "grade": "grade8"}
    )
    print(f"WITH FILTER: {len(docs2)} results")

asyncio.run(test())