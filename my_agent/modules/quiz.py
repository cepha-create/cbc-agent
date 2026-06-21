from my_agent.utils.llm import llm_client
from my_agent.utils.state import StudentState
from langchain_core.output_parsers import JsonOutputParser, StrOutputParser
from langgraph.graph import StateGraph, START, END
from mcp.client.streamable_http import streamable_http_client
from mcp import ClientSession
from my_agent.config import settings
from typing import Literal
import json
from my_agent.prompts import (
    TESTING_CLASSIFY_PROMPT,
    GENERATE_QUESTION_PROMPT,
    DECISION_PROMPT,
    CHECK_ANSWER_PROMPT,
    HINT_PROMPT
)

#--- TESTING MODE NODES ---#
async def testing_node(state: StudentState) -> dict:
    # 1. Safely extract ONLY what this node cares about
    query = state.question.strip().lower()

    # 2. Build the chain
    chain = TESTING_CLASSIFY_PROMPT | llm_client | StrOutputParser()

    # 3. Async invoke
    result = await chain.ainvoke({
        "user_text": query
    })

    cleaned_result = result.strip().lower().replace('"', '').replace("'", "")
     
    # 4. Check the condition using the clean string
    if cleaned_result == 'trigger':
        return {
            "test_topic": query,       
            "intent": cleaned_result
        }
    
    if cleaned_result == 'out_of_bounds':
        return{
            "intent": cleaned_result,
            "answer":"👋 Quick reminder: We are currently in testing mode! 📝 "
        }
    
    # Updates the intent state for response, control_next, or control_explain
    return {"intent": cleaned_result}

async def pick_fact_node(state: StudentState) -> dict:
    # 1. Safely extract ONLY what this node cares about
    grade = state.grade.lower().replace(" ", "")
    subject = state.subject.lower()
    topic = state.test_topic
    mastered_hashes = state.mastered_hashes if hasattr(state, 'mastered_hashes') else []
    documents_list = []

    # 2. Open the modern Streamable HTTP connection
    async with streamable_http_client(settings.MCP_URL) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            # Initialize the session handshake
            await session.initialize()

            # --- GET A DOC --- #
            strict_response = await session.call_tool(
                name="pick_fact", 
                arguments={"query": topic, "subject": subject, "grade": grade, "mastered_hashes": mastered_hashes}
            )

            # Check if we received a valid text response from the tool content array
            if strict_response and hasattr(strict_response, 'content') and strict_response.content:
              if len(strict_response.content) > 0 and hasattr(strict_response.content[0], 'text') and strict_response.content[0].text:
                try:
                    # FastMCP converts your tool output to a JSON string. Parse it back!
                    parsed_data = json.loads(strict_response.content[0].text)

                    if isinstance(parsed_data, dict):
                        documents_list = [parsed_data]
                    elif isinstance(parsed_data, list):
                        documents_list = parsed_data  # Already a list of dicts
                    else:
                        documents_list = []
                except Exception as e:
                    print(f"❌ JSON Parsing Error in pick_fact_node: {e}")
                    documents_list = []

    return {
        "documents": documents_list, 
    }

async def generate_question_node(state: StudentState) -> dict:
    # 1. Get what this node only cares about
    grade = state.grade.lower().replace(" ", "")
    subject = state.subject.lower()
    content = state.documents
    hash = content[0].get("img_id")
    if not content:
        return {}
    
    local_tracking = dict(getattr(state, "correct_questions_by_hash", {}))
    already_asked_questions = local_tracking.get(hash, [])
    
    # 2. Generate question
    chain = GENERATE_QUESTION_PROMPT | llm_client | JsonOutputParser()
    result = await chain.ainvoke({
        "fact": content,
        "grade": grade,
        "subject": subject,
        "exclude_questions": already_asked_questions
    })

    return{
        "answer": result.get("question"), # Question to be sent to UI
        "expected_answer": result.get("answer"), # The hidden correct answer
        "current_test_fact": result.get("question"), # Keeping track of the question that was generated
        "current_test_hash": hash # Keeping track of hash(img_id) being used to generate the question
    }

async def check_answer_node(state: StudentState) -> dict:
    # 1. Get vars that this node cares about
    answer = state.expected_answer
    student_answer = state.question
    fact = state.current_test_fact
    current_hash = state.current_test_hash

    # 2. Build the chain
    chain = CHECK_ANSWER_PROMPT | llm_client | StrOutputParser()
    result = await chain.ainvoke({
        "expected": answer,
        "user_answer": student_answer
    })

    updated_mastered_hashes = list(getattr(state, "mastered_hashes", []))
    local_tracking = dict(getattr(state, "correct_questions_by_hash", {}))

    # 3. The correct answer route
    if result.strip().lower() == "yes": 
        # Ensure our hash dictionary exists locally
        if current_hash not in local_tracking:
            local_tracking[current_hash] = []
            
        # Add the question text ONLY if they haven't gotten this specific question right before
        if fact not in local_tracking[current_hash]:
            local_tracking[current_hash].append(fact)

        # 🏆 Check if they reached the mastery threshold (3 distinct correct questions)
        if len(local_tracking[current_hash]) >= 3:
            if current_hash not in updated_mastered_hashes:
                updated_mastered_hashes.append(current_hash)
        
        return {
            "answer": "Correct! ✅",
            "test_attempts": 0,               # Reset wrong attempt counter
            "expected_answer": None,           # Clear question-specific variables
            "current_test_fact": None,
            "intent": "control_next",         # Signal for the router to pick a new topic/question
            "mastered_hashes": updated_mastered_hashes,
            "correct_questions_by_hash": local_tracking
        }

    # 4. The wrong answer route
    if result.strip().lower() == "no":
        new_attempts = getattr(state, "test_attempts", 0) + 1

        if new_attempts == 1:
            # First wrong answer: Trigger the hint route!
            return {
                "test_attempts": new_attempts,
                "intent": "provide_hint" 
            }

        if new_attempts == 2:
            # Second wrong answer
            return {
                "intent":"control_explain",
                "expected_answer": answer, # The answer to the question
                "current_test_fact": fact, # The question
                "test_attempts": 0 # Reset attempts for their next testing session
            }
        
    return {}

async def hint_node(state: StudentState) -> dict:
    # 1. Get vars that this node cares about
    wrong_answer = state.question
    fact = state.current_test_fact
    grade = state.grade.lower().replace(" ", "")
    subject = state.subject.lower()

    # 2. Build the chain
    chain = HINT_PROMPT | llm_client | StrOutputParser()
    hint = await chain.ainvoke({
        "user_answer":wrong_answer,
        "fact": fact,
        "grade": grade,
        "subject":subject
    })

    # 3. Update state
    return{
        "answer": f"Not quite! 💡 {hint}",
    }

async def explanations_node(state:StudentState) -> dict:
    # 1. Get the vars that this node cares about
    answer_to_que = state.expected_answer
    the_que = state.current_test_fact
    content = state.documents

    # 2. Build the chain
    chain = DECISION_PROMPT | llm_client | StrOutputParser()
    result = await chain.ainvoke({
        "answer": answer_to_que,
        "question": the_que,
        "content" : content 
    })

    return{
        "answer": result,               # The text explanation sent to the student UI
        "expected_answer": None,         # Clear the ground truth since this quiz question is done
        "current_test_fact": None,       # Clear the question context
        "test_attempts": 0               # Reset attempts to 0 for a clean state
    }

# Initialize the workflow graph using your Pydantic schema
workflow = StateGraph(StudentState)

# =====================================================================
# 1. REGISTER THE GRAPH NODES
# =====================================================================
workflow.add_node("testing_node", testing_node)
workflow.add_node("explanations_node", explanations_node)
workflow.add_node("check_answer_node", check_answer_node)
workflow.add_node("hint_node", hint_node)
workflow.add_node("pick_fact_node", pick_fact_node)
workflow.add_node("generate_question_node", generate_question_node)

# =====================================================================
# 2. DEFINE THE FIXED EDGES
# =====================================================================
workflow.add_edge(START, "testing_node")
workflow.add_edge("pick_fact_node", "generate_question_node")

workflow.add_edge("generate_question_node", END)
workflow.add_edge("hint_node", END)
workflow.add_edge("explanations_node", END)

# =====================================================================
# 3. DEFINE THE CONDITIONAL ROUTER FUNCTIONS
# =====================================================================

def route_from_testing(state: StudentState) -> str:
    """
    Evaluates the intent processed from the user's incoming message text.
    """
    intent = getattr(state, "intent", "")
    if intent:
        intent = str(intent).strip().lower()
    if intent == "out_of_bounds":
        return "exit_graph"
    if intent == "control_explain":
        return "explanations_node"
    elif intent == "response":
        return "check_answer_node"
    elif intent == "trigger" or intent == "control_next" or intent == "academic":
        return "pick_fact_node"
    
    return "pick_fact_node"


def route_from_check_answer(state: StudentState) -> str:
    """
    Routes based on grading logic updated inside check_answer_node.
    Your answer checker node should update state.intent or track attempts!
    """
    intent = getattr(state, "intent", "").strip().lower()
    
    # If check_answer_node marked the student as correct, advance them!
    if intent == "control_next":
        return "pick_fact_node"
        
    # If incorrect, go to hint node first
    elif intent == "provide_hint":
        return "hint_node"
    
    # If incorrect again go to explanations node
    if intent == "control_explain":
        return "explanations_node"
    
    return "hint_node"

# =====================================================================
# 4. BIND THE CONDITIONAL ROUTING MAPS
# =====================================================================

workflow.add_conditional_edges(
    "testing_node",
    route_from_testing,
    {
        "exit_graph": END,
        "explanations_node": "explanations_node",
        "check_answer_node": "check_answer_node",
        "pick_fact_node": "pick_fact_node"
    }
)

workflow.add_conditional_edges(
    "check_answer_node",
    route_from_check_answer,
    {
        "pick_fact_node": "pick_fact_node",
        "hint_node": "hint_node",
        "explanations_node": "explanations_node"
    }
)

# =====================================================================
# 5. COMPILE THE MACHINE
# =====================================================================
quiz_agent = workflow.compile()