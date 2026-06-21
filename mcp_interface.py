from my_agent.utils.tools import pick_textbook_fact, get_textbook_img, retrieve_textbook
from mcp.server.fastmcp import FastMCP
from typing import List, Optional, Dict, Any
from my_agent.config import settings

#--- INITIALIZATION ---#
mcp = FastMCP("NairobiStudyHub", stateless_http=True, host=settings.MCP_HOST, port=settings.MCP_PORT)

#--- TOOLS ---#
@mcp.tool()
async def retrieve_text(query: str, subject: str, grade: str) -> list:
    """Search the textbook for broad information on a specific topic."""
    return await retrieve_textbook(query, subject, grade)

@mcp.tool()
async def pick_fact(query: str, subject: str, grade: str, mastered_hashes: List[str] = None) -> Optional[Dict[str, Any]]:
    """Pick a specific, high-quality fact from the textbook while skipping mastered ones."""
    return await pick_textbook_fact(query, subject, grade, mastered_hashes)

@mcp.tool()
async def get_img(documents: list) -> dict:
    """Retrieve a base64 encoded image for the provided document list."""
    return await get_textbook_img(documents)

if __name__ == "__main__":
    mcp.run(transport='streamable-http')
    