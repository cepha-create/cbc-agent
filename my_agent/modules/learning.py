from my_agent.utils.llm import llm_client
from my_agent.utils.state import StudentState
from langsmith import traceable
from langchain_core.output_parsers import JsonOutputParser, StrOutputParser
from langgraph.graph import StateGraph, START, END
from typing import Literal
from my_agent.prompts import (
    LEARNING_CLASSIFY_PROMPT,
    GENERATE_ANSWER_PROMPT,
    CASUAL_HANDLER_PROMPT
)
from groq import RateLimitError
from fastapi import HTTPException
from my_agent.utils.tools import retrieve_textbook
from my_agent.utils.illustration_service import generate_original_illustration
import re



#--- LEARNING MODE NODES ---#
@traceable(name="learning_node")
async def learning_node(state: StudentState) -> dict:
    """
    Extracts the user's question and subject to classify their intent,
    returning ONLY the updated state modifications.
    """
    query = state.question
    subject = state.subject
    # We reference grade here to normalize it for the state update
    grade = state.grade 
    history = getattr(state, "history", []) or []

    history_str = (
        "\n".join([f"{turn['role']}: {turn['text']}" for turn in history])
        if history
        else "No prior conversation."
    )

    try:
        chain = LEARNING_CLASSIFY_PROMPT | llm_client | JsonOutputParser()
        result = await chain.ainvoke({
            "question": query,
            "subject": subject,
            "history_str": history_str
        })
    except RateLimitError:
        raise HTTPException(status_code=429, detail="Service busy, please try again in a moment")

    # Return the existing updates + the normalized fields for the state
    return {
        "intent": result.get("intent"),
        "level": result.get("level"),
        "need_retrieval": result.get("need_retrieval"),
        "need_decider": result.get("need_decider"),
        "mode":result.get("mode"),
        # Normalized values are pushed to state here:
        "subject": subject.lower().strip() if subject else None,
        "grade": grade.lower().replace(" ", "") if grade else None,
    }

@traceable(name="casual_handler_node")
async def casual_handler_node(state: StudentState) -> dict:
    query = state.question
    subject = state.subject
    history = getattr(state, "history", []) or []

    history_str = (
        "\n".join([f"{turn['role']}: {turn['text']}" for turn in history])
        if history
        else "No prior conversation."
    )

    try:
        chain = CASUAL_HANDLER_PROMPT | llm_client.bind(max_completion_tokens=500) | StrOutputParser()
        answer = await chain.ainvoke({
            "question": query,
            "subject": subject,
            "history": history_str
        })
    except RateLimitError:
        raise HTTPException(status_code=429, detail="Service busy, please try again in a moment")

    answer = str(answer) if answer is not None else ""

    return {
        "answer": answer,
        "history": [
            {"role": "user", "text": str(query) if query is not None else ""},
            {"role": "assistant", "text": answer}
        ]
    }

@traceable(name="retrieval_node")
async def retrieval_node(state: StudentState) -> dict:
    grade = state.grade.lower().replace(" ", "")
    subject = state.subject.lower()
    query = state.question

    documents_list = await retrieve_textbook(query, subject, grade)

    return {"documents": documents_list}

@traceable(name="decider_node")
async def decider_node(state: StudentState) -> dict:
    """
    Generates a fresh, original illustration for the retrieved concept
    rather than serving the source textbook's scanned page — the scan
    itself is never displayed to users. See illustration_service.py.
    """
    raw_documents = getattr(state, "documents", []) or []
    if not raw_documents:
        return {"image_payload": None}

    top_doc = raw_documents[0]
    context_text = top_doc.get("content", "")
    subject = state.subject
    grade = state.grade

    img_id = await generate_original_illustration(context_text, subject, grade)

    image_payload = {
        "content": "generated_illustration",
        "img_id": img_id,
    } if img_id else None

    return {"image_payload": image_payload}

def sanitize_for_history(answer: str) -> str:
    """
    Strips quiz_json blocks before storing into history, so future turns
    don't see raw quiz JSON in history_str and pattern-match into
    generating a quiz again when mode isn't testing.
    """
    if "```quiz_json" in answer:
        return "[Generated a quiz for the student]"
    return answer

@traceable(name="generate_answer_node")
async def generate_answer_node(state: StudentState) -> dict:
    grade = state.grade.lower().replace(" ", "")
    subject = state.subject
    query = state.question
    level = state.level
    docs = state.documents
    mode = state.mode.lower()
    history = getattr(state, "history", []) or []

    if docs is None:
        docs = []

    context_text = "\n\n".join([d['content'] for d in docs]) if docs else "No textbook reference available."
    history_str = (
        "\n".join([f"{turn['role']}: {turn['text']}" for turn in history])
        if history
        else "No prior conversation."
    )

    try:
        chain = GENERATE_ANSWER_PROMPT | llm_client.bind(max_completion_tokens=3000) | StrOutputParser()
        answer = await chain.ainvoke({
            "context": context_text,
            "grade": grade,
            "subject": subject,
            "question": query,
            "level": level,
            "mode":mode,
            "history_str": history_str
        })
    except RateLimitError:
        raise HTTPException(status_code=429, detail="Service busy, please try again in a moment")

    answer = str(answer) if answer is not None else ""

    return {
        "answer": answer,
        "level": level,
        "history": [
            {"role": "user", "text": str(query) if query is not None else ""},
            {"role": "assistant", "text": sanitize_for_history(answer)}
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

    if not need_retrieval and not need_decider:
        return "generate"

    return "generate"


def route_after_retrieval(state: StudentState) -> Literal["decider", "generate"]:
    need_decider = getattr(state, "need_decider", False) or False

    if need_decider:
        return "decider"

    return "generate"


# Initialize the state-managed workflow graph
workflow = StateGraph(StudentState)

workflow.add_node("learning", learning_node)
workflow.add_node("casual_handler", casual_handler_node)
workflow.add_node("retrieval", retrieval_node)
workflow.add_node("decider", decider_node)
workflow.add_node("generate", generate_answer_node)

workflow.add_edge(START, "learning")

workflow.add_conditional_edges(
    "learning",
    route_after_learning,
    {
        "casual": "casual_handler",
        "retrieve": "retrieval",
        "generate": "generate"
    }
)

workflow.add_conditional_edges(
    "retrieval",
    route_after_retrieval,
    {
        "decider": "decider",
        "generate": "generate"
    }
)

workflow.add_edge("decider", "generate")
workflow.add_edge("casual_handler", END)
workflow.add_edge("generate", END)

learning_agent = workflow.compile()