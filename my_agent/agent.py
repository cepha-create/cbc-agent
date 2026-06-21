# agent.py
from langgraph.graph.state import StateGraph, START, END, Checkpointer
from psycopg_pool import AsyncConnectionPool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from my_agent.utils.state import StudentState
from typing import Literal
import os

# 1. Import your compiled sub-graphs
from my_agent.modules.learning import learning_agent 
from my_agent.modules.quiz import quiz_agent

_checkpointer : AsyncPostgresSaver | None = None

# 2. Initialize PostgreSQL checkpointer
def get_checkpointer(pool: AsyncConnectionPool) -> AsyncPostgresSaver :
    global _checkpointer
    if _checkpointer is None:
        _checkpointer = AsyncPostgresSaver(pool)
    return _checkpointer

async def clear_state_node(state: StudentState) -> dict:
    return {
        "documents": None,
        "answer": None,
        "image_payload": None,
        "intent": None
    }

# 2. Define the mode router function
def route_by_mode(state: StudentState) -> Literal["learning_node", "testing_node", "unsupported_mode"]:
    mode = state.mode.lower().strip() if state.mode else "learning"
    
    # 🎯 Route straight to your learning module
    if mode == "learning":
        return "learning_node"
        
    # 🎯 Route straight to your brand-new testing loop
    if mode == "testing":
        return "testing_node"
        
    # Safety catch-all for any other unexpected modes
    return "unsupported_mode"

# Dummy node to safely catch unsupported modes during development
async def fallback_mode_node(state: StudentState) -> dict:
    return {"answer": f"The system is currently optimized for learning mode. '{state.mode}' mode is coming soon!"}


# =====================================================================
# 3. MASTER GRAPH ASSEMBLY
# =====================================================================
async def get_graph(checkpointer: Checkpointer):
    # 1. Initialize the StateGraph inside the function
    master_workflow = StateGraph(StudentState)

    # 2. Register your nodes
    master_workflow.add_node("clear_state_node", clear_state_node)
    master_workflow.add_node("learning_node", learning_agent)
    master_workflow.add_node("testing_node", quiz_agent)
    master_workflow.add_node("unsupported_mode_handler", fallback_mode_node)

    # 3. Define the routing logic
    master_workflow.add_edge(START, "clear_state_node")

    master_workflow.add_conditional_edges(
        "clear_state_node",
        route_by_mode,
        {
            "learning_node": "learning_node",
            "testing_node": "testing_node",
            "unsupported_mode": "unsupported_mode_handler"
        }
    )

    master_workflow.add_edge("learning_node", END)
    master_workflow.add_edge("testing_node", END)
    master_workflow.add_edge("unsupported_mode_handler", END)

    # 4. Compile with the injected checkpointer
    master_workflow = master_workflow.compile(checkpointer=checkpointer)
    return master_workflow