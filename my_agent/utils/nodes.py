from langsmith import traceable
from langchain_core.output_parsers import JsonOutputParser, StrOutputParser
from langchain_mcp_adapters.client import MultiServerMCPClient
from my_agent.utils.state import StudentState
from llm import llm_client  
import random

from . import (
    TESTING_CLASSIFY_PROMPT,
    LEARNING_CLASSIFY_PROMPT,
    DECISION_PROMPT,
    GENERATE_ANSWER_PROMPT,
    GENERATE_QUESTION_PROMPT,
    CHECK_ANSWER_PROMPT,
    HINT_PROMPT,
    CASUAL_HANDLER_PROMPT
)

mcp_client = MultiServerMCPClient()

# --- Learning Node ---
@traceable(run_type="llm")
async def learning_node(state: StudentState) -> StudentState:
    """
    The Academic Classifier. 
    It determines the depth of the lesson and decides 
    if we can take the 'Red Arrow' shortcut.
    """
    user_text = state.get("question", "")
    subject = state.get("subject", "General")
    
    # In a future step, 'history' will be pulled from state via Checkpoints.
    # For now, we pass an empty list or the current context.
    history = state.get("history", [])

    # The prompt must instruct the LLM to return JSON with these specific keys
    chain = LEARNING_CLASSIFY_PROMPT | llm_client | JsonOutputParser()

    # The Agent analyzes the input to set the Liberty flags
    result = await chain.ainvoke({
        "question": user_text,
        "subject": subject,
        "history": history
    })

    # We extract the 'intent', 'level', and 'liberty flags' from the LLM's decision
    return {
        **state,
        "intent": result.get("intent", "learning"),
        "level": result.get("level", 1),
        "need_retrieval": result.get("need_retrieval", True),
        "need_decider": result.get("need_decider", True)
    }

# --- Testing Node ---
@traceable(run_type="llm")
async def testing_node(state: StudentState) -> StudentState:
    user_text = state["question"]

    # Build chain: prompt -> llm -> string parser
    chain = TESTING_CLASSIFY_PROMPT | llm_client | StrOutputParser()

    # Async invoke
    category = (await chain.ainvoke({"user_text": user_text})).strip().lower()

    if category in ["trigger", "response", "control_next", "control_explain"]:
        return {**state, "intent": category, "level": 1}

    # If not matched, just return state unchanged
    return state

# --- Casual Handler ---
@traceable(run_type="llm")
async def casual_handler_node(state: StudentState) -> StudentState:
    

    # Build chain: prompt -> llm -> string parser
    chain = CASUAL_HANDLER_PROMPT | llm_client | StrOutputParser()

    # Async invoke with subject/grade context
    answer = await chain.ainvoke({
        "question": state["question"],
        "subject": state["subject"],
        "grade": state["grade"]
    })

    # Return updated state immutably
    return {**state, "answer": answer}

# --- Decision Node ---
@traceable(run_type="llm")
async def decider_node(state: StudentState) -> StudentState:
    """
    Decides whether to attach ONE best base64 image via MCP.
    Maintains original output structure: content, image_b64, and hash.
    """
    approved_docs = []
    image_attached = False  # Track so we only send the "Best" image
    
    # 1. Define the decision chain using the pre-pulled hub prompt
    decision_chain = DECISION_PROMPT | llm_client | StrOutputParser()
    
    for doc in state.get("documents", []):
        img_b64 = None
        
        # 2. Logic: Only evaluate for an image if we haven't attached one yet
        if not image_attached and doc.get("img_id"):
            # Use ainvoke for high-concurrency support
            response = await decision_chain.ainvoke({
                "question": state["question"], 
                "content": doc["content"],
                "grade": state["grade"]
            })
            
            # Match your previous 'yes/no' logic
            needs_image = "yes" in response.lower()

            if needs_image:
                try:
                    # 3. MCP Integration: Fetch the heavy data only when approved
                    # Using the resource URI format we defined in the MCP server
                    img_b64 = await mcp_client.read_resource(f"study://diagrams/{doc['img_id']}")
                    image_attached = True 
                except Exception as e:
                    # Log error but keep going so the student still gets the text
                    print(f"⚠️ MCP Resource Error for {doc['img_id']}: {e}")

        # 4. PRESERVE OUTPUT: Keep your exact keys for the UI
        # We map img_id to 'hash' as per your requirement
        approved_docs.append({
            "content": doc["content"],
            "image_b64": img_b64, # Will be None for 2 of the 3 docs
            "hash": doc.get("img_id") 
        })

    return {**state, "final_docs": approved_docs}

# --- Generate Answer Node ---
@traceable(run_type="llm")
async def generate_answer_node(state: StudentState) -> StudentState:
    docs = state.get("final_docs") or state.get("documents") or []
    
    # Simple boolean flags
    has_docs = len(docs) > 0
    # Check sources only if we actually have docs
    is_official = any(d.get("source") == "textbook" for d in docs) if has_docs else False
    is_external = any(d.get("source") == "external" for d in docs) if has_docs else False

    # Standardize the context string
    context_text = "\n\n".join([d['content'] for d in docs]) if has_docs else "No textbook matches."

    chain = GENERATE_ANSWER_PROMPT | llm_client | StrOutputParser()

    answer = await chain.ainvoke({
        "question": state["question"],
        "context": context_text,
        "has_docs": has_docs,
        "is_official": is_official,
        "is_external": is_external,
        "grade": state["grade"],
        "subject": state["subject"]
    })

    return {
        **state,
        "answer": answer,
        "mode": {1: "normal", 2: "analogy", 3: "diagnostic"}.get(state["level"], "normal")
    }

# --- Check Answer Node ---
@traceable(run_type="llm")
async def check_answer_node(state: StudentState) -> StudentState:
    user_text = state["question"].lower().strip()
    # The specific short answer we are looking for
    expected = state.get("expected_answer", "").lower().strip()

    # The AI only looks at the specific expected answer to decide YES/NO
    chain = CHECK_ANSWER_PROMPT | llm_client | StrOutputParser()
    result = await chain.ainvoke({"expected": expected, "user_answer": user_text})

    if result.strip().lower() == "yes":
        mastered = state.get("mastered_hashes", [])
        if state.get("current_test_hash"):
            mastered.append(state["current_test_hash"])
        
        return {
            **state,
            "answer": "Correct! ✅",
            "test_attempts": 0,
            "mastered_hashes": mastered,
            "need_retrieval": True, 
            "need_decider": False,
            "expected_answer": None # Clear it for the next question
        }

    # WRONG → Increment attempts
    new_attempts = state.get("test_attempts", 0) + 1
    
    if new_attempts >= 2:
        # STRIKE 2: THE BRIDGE
        # We switch to 'learning' so the Generator knows to use the 
        # 'current_fact_summary' to explain the concept.
        return {
            **state,
            "test_attempts": new_attempts,
            "need_retrieval": False, 
            "need_decider": False,
            "intent": "learning" 
        }

    return {**state, "test_attempts": new_attempts}

# --- Hint Node ---
@traceable(run_type="llm")
async def hint_node(state: StudentState) -> StudentState:
    user_text = state["question"].lower().strip()


    chain = HINT_PROMPT | llm_client | StrOutputParser()
    hint = await chain.ainvoke({
        "fact": state["current_test_fact"],
        "user_answer": user_text,
        "grade": state["grade"],
        "subject": state["subject"]
    })

    return {
        **state,
        "answer": f"Not quite! 💡 {hint}",
        "mode": "testing"
    }

# --- Generate Question Node ---
@traceable(run_type="llm")
async def generate_question_node(state: StudentState) -> StudentState:
    """
    Creates a test question + expected short answer from a fact.
    Ensures output remains identical to previous implementation.
    """
    fact = state.get("current_test_fact")
    if not fact:
        return state

    # Chain: Prompt -> LLM -> JSON Parser
    chain = GENERATE_QUESTION_PROMPT | llm_client | JsonOutputParser()

    # Async invoke to support 100k concurrency
    result = await chain.ainvoke({
        "fact": fact,
        "grade": state["grade"],
        "subject": state["subject"]
    })

    # We map the JSON keys exactly as your old code expected
    return {
        **state,
        "answer": result.get("question"),      # The question the student sees
        "expected_answer": result.get("answer"), # The hidden correct answer
        "mode": "testing"
    }

@traceable(run_type="tool")
async def retrieval_node(state: StudentState) -> StudentState:
    
    subject = state["subject"].lower()
    grade = state["grade"].lower().replace(" ", "")
    
    # --- STEP 1: STRICT SEARCH ---
    docs = await mcp_client.call_tool(
        "Nairobi-Study-Hub", "search_curriculum", 
        {"query": state["question"], "subject": subject, "grade": grade}
    )
    if docs:
        for d in docs: d["source"] = "textbook"
        return {**state, "documents": docs}

    # --- STEP 2: CROSS-GRADE SEARCH (If Step 1 returned []) ---
    docs = await mcp_client.call_tool(
        "Nairobi-Study-Hub", "search_curriculum", 
        {"query": state["question"], "subject": "any", "grade": "any"}
    )
    if docs:
        for d in docs: d["source"] = "external"
        return {**state, "documents": docs}

    # --- STEP 3: NO MATCHES FOUND ---
    # We return an empty list so the Generate Node knows to use its 'own brain'
    return {**state, "documents": []}


@traceable(run_type="llm")
async def pick_fact_node(state: StudentState) -> StudentState:
    """
    Independent test fact picker. 
    Calls MCP with k=10 specifically for diagnostic mode.
    """
    # 1. Clean up search terms
    subject = state["subject"].lower()
    grade = state["grade"].lower().replace(" ", "")
    
    # 2. Fetch the 'Wide Net' specifically for this test
    # We call the MCP tool directly here instead of using state["documents"]
    docs = await mcp_client.call_tool(
        "Nairobi-Study-Hub", 
        "search_curriculum", 
        {
            "query": state["question"], # e.g., "Photosynthesis"
            "subject": subject, 
            "grade": grade, 
            "k": 10
        }
    )

    if not docs:
        return {**state, "answer": "I couldn't find enough textbook facts to start a test on that topic."}

    # 3. Filter against mastered hashes
    mastered = state.get("mastered_hashes", [])
    available_docs = [d for d in docs if d.get("img_id") not in mastered]

    if not available_docs:
        return {**state, "answer": "Hongera! You've already mastered everything in this topic!"}

    # 4. Pick the random winner
    selected_doc = random.choice(available_docs)
    
    # 5. Generate Question (using your existing helper)
    qa = await generate_question_node(
        fact=selected_doc["content"],
        grade=state["grade"],
        subject=state["subject"]
    )

    return {
        **state,
        "current_test_fact": selected_doc["content"],
        "current_test_hash": selected_doc["img_id"],
        "expected_answer": qa["answer"],
        "answer": qa["question"],
        "test_attempts": 0,
        "mode": "diagnostic"
    }