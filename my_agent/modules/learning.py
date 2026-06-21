from my_agent.utils.llm import llm_client
from my_agent.utils.state import StudentState
from langchain_core.output_parsers import JsonOutputParser, StrOutputParser
from langgraph.graph import StateGraph, START, END
from mcp.client.streamable_http import streamable_http_client
from mcp import ClientSession
from typing import Literal
from my_agent.config import settings
import json
from my_agent.prompts import (
    LEARNING_CLASSIFY_PROMPT,
    GENERATE_ANSWER_PROMPT,
    CASUAL_HANDLER_PROMPT
)

#--- LEARNING MODE NODES ---#
async def learning_node(state: StudentState) -> dict:
    """
    Extracts the user's question and subject to classify their intent,
    returning ONLY the updated state modifications.
    """
    # 1. Safely extract ONLY what this node cares about
    query = state.question
    subject = state.subject
    history = getattr(state, "history", []) or []

    history_str = (
        "\n".join([f"{turn['role']}: {turn['text']}" for turn in history])
        if history
        else "No prior conversation."
    )
    
    # 2. Run your classification chain
    chain = LEARNING_CLASSIFY_PROMPT | llm_client | JsonOutputParser()
    result = await chain.ainvoke({
        "question": query,
        "subject": subject,
        "history_str": history_str
    })
    

    # 3. Return ONLY the new updates. 
    return {
        "intent": result.get("intent"),
        "level": result.get("level"),
        "need_retrieval": result.get("need_retrieval"),
        "need_decider": result.get("need_decider"),

    }

async def casual_handler_node(state: StudentState) -> dict:
    # 1. Safely extract ONLY what this node cares about
    query = state.question
    subject = state.subject
    history = getattr(state, "history", []) or []

    history_str = (
        "\n".join([f"{turn['role']}: {turn['text']}" for turn in history])
        if history
        else "No prior conversation."
    )

    # 2. Build chain
    chain = CASUAL_HANDLER_PROMPT | llm_client.bind(max_completion_tokens=150) | StrOutputParser()
    answer = await chain.ainvoke({
        "question": query,
        "subject": subject,
        "history": history_str
    })
    answer = str(answer) if answer is not None else ""

    # Return updated state immutably
    return {
        "answer": answer,
        "history": [
            {"role": "user", "text": str(query) if query is not None else ""},
            {"role": "assistant", "text": answer}
        ]
    }

async def retrieval_node(state: StudentState) -> dict:
    # 1. Safely extract ONLY what this node cares about
    grade = state.grade.lower().replace(" ", "")
    subject = state.subject.lower()
    query = state.question
    documents_list=[]

    # 2. Open the modern Streamable HTTP connection
    async with streamable_http_client(settings.MCP_URL) as (read, write, _):
        async with ClientSession(read, write) as session:
            # Initialize the session handshake
            await session.initialize()

            # --- STRICT SEARCH --- #
            strict_response = await session.call_tool(
                name="retrieve_text", 
                arguments={"query": query, "subject": subject, "grade": grade}
            )

            if strict_response.content and strict_response.content[0].text:
                # FastMCP converts your list of dicts to a JSON string. We parse it back!
                parsed_data = json.loads(strict_response.content[0].text)

                # If the MCP server sent a single dictionary, wrap it inside a list []
                if isinstance(parsed_data, dict):
                   documents_list = [parsed_data]
                else:
                   documents_list = parsed_data  # It's already a list of dicts
    
    return {"documents": documents_list}

async def decider_node(state: StudentState) -> dict:
    # 1. Grab the raw documents found by your retrieval node
    raw_documents = getattr(state, "documents", []) or []
    b64_string = None 

    # 2. Open the modern Streamable HTTP connection to your FastMCP server
    async with streamable_http_client(settings.MCP_URL) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()

            img_response = await session.call_tool(
                name="get_img",
                arguments={"documents": raw_documents}
            )

            # 3. Parse the JSON text string directly into our b64_string variable
            if img_response.content and img_response.content[0].text:
                img_data = json.loads(img_response.content[0].text)
                if img_data:
                    b64_string = img_data.get("img")

    # 3. Create and append the standalone image payload wrapper
    image_payload = {
        "content": "top_query_image",
        "img_id": raw_documents[0].get("img_id") if raw_documents else None,
        "b64_string": b64_string 
    }
    
    # 4. Return this cleanly to state variable
    return {
        "image_payload": image_payload
    }

async def generate_answer_node(state: StudentState) -> dict:
    
    #--- GET THE VARS ---#
    grade = state.grade.lower().replace(" ", "")
    subject = state.subject
    query = state.question
    level = state.level
    docs = state.documents
    history = getattr(state, "history", []) or []

  
    if docs is None:
        docs = []

    context_text = "\n\n".join([d['content'] for d in docs]) if docs else "No textbook reference available."
    history_str = (
        "\n".join([f"{turn['role']}: {turn['text']}" for turn in history])
        if history
        else "No prior conversation."
    )

    #--- LLM CALL ---#
    chain = GENERATE_ANSWER_PROMPT | llm_client.bind(max_completion_tokens=600) | StrOutputParser()

    answer = await chain.ainvoke({
        "context": context_text,
        "grade": grade,
        "subject": subject,
        "question": query,
        "level": level,
        "history_str": history_str
    })
    answer = str(answer) if answer is not None else ""

    return {
        "answer": answer,
        "level": level,
        "history": [
            {"role": "user", "text": str(query) if query is not None else ""},
            {"role": "assistant", "text": answer}
        ]
    }

def route_after_learning(state: StudentState) -> Literal["casual", "retrieve", "generate"]:
    intent = state.intent 
    need_retrieval = getattr(state, "need_retrieval", False) or False
    need_decider = getattr(state, "need_decider", False) or False

    if intent == "casual" or intent == "out_of_bounds":
        return "casual"
        
    if need_retrieval:
        return "retrieve"
        
    # If academic, but both retrieval and decider are False (e.g., "What is 4*4?")
    if not need_retrieval and not need_decider:
        return "generate"
        
    # Default fallback safety
    return "generate"

def route_after_retrieval(state: StudentState) -> Literal["decider", "generate"]:
    need_decider = getattr(state, "need_decider", False) or False
    
    if need_decider:
        return "decider"
        
    # If need_decider is False, skip straight to generating the answer
    return "generate"

# Initialize the state-managed workflow graph
workflow = StateGraph(StudentState)

# Add all of your architectural execution nodes
workflow.add_node("learning", learning_node)
workflow.add_node("casual_handler", casual_handler_node)
workflow.add_node("retrieval", retrieval_node)
workflow.add_node("decider", decider_node)
workflow.add_node("generate", generate_answer_node)

# --- Define Your Structural Routing Rules ---

# Rule A: Always start the execution flow directly at your classification hub
workflow.add_edge(START, "learning")

# Rule B: Run your intent and flag router immediately after the learning classification
workflow.add_conditional_edges(
    "learning",
    route_after_learning,
    {
        "casual": "casual_handler",
        "retrieve": "retrieval",
        "generate": "generate"
    }
)

# Rule C: Route after database operations based on your document structure needs
workflow.add_conditional_edges(
    "retrieval",
    route_after_retrieval,
    {
        "decider": "decider",
        "generate": "generate"
    }
)

# Rule D: Direct transitions and terminal exit states
workflow.add_edge("decider", "generate")   # Once structured, send payloads straight to generation
workflow.add_edge("casual_handler", END)    # Out-of-bounds and chat finishes here
workflow.add_edge("generate", END)          # Final academic answers exit here

# =====================================================================
# 3. COMPILE THE AGENT
# =====================================================================
learning_agent = workflow.compile()