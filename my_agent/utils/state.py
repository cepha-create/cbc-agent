# ==========================================
# 1. IMPORTS FIRST
# ==========================================
from pydantic import BaseModel, Field, field_validator
from typing import List, Dict, Any, Optional, Annotated

# ==========================================
# 2. REDUCER FUNCTION SECOND (Standalone)
# ==========================================
def token_capped_history_reducer(current: list, incoming: list) -> list:
    """
    Combines message lists and enforces a strict ~800 token ceiling 
    (3,200 characters) by evicting the oldest messages first.
    """
    if current is None: current = []
    if incoming is None: incoming = []
    
    combined = current + incoming
    char_budget = 3200  
    trimmed_history = []
    
    for message in reversed(combined):
        if not message: continue
        message_text = message.get("text", "")
        message_len = len(message_text)
        
        if char_budget - message_len < 0:
            break
            
        trimmed_history.insert(0, message)
        char_budget -= message_len
        
    return trimmed_history

# ==========================================
# 3. YOUR STATE CLASS THIRD
# ==========================================
class StudentState(BaseModel):
    # --- 📥 REQUIRED ---
    question: str
    subject: str
    grade: str
    mode: str

    # --- ⚙️ INTERNALLY MANAGED ---
    intent: Optional[str] = None
    need_retrieval: Optional[bool] = False
    need_decider: Optional[bool] = False

    documents: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    answer: Optional[str] = None
    level: Optional[int] = 1 
    image_payload: Optional[Dict[str, Any]] = None

    # --- Metrics ---
    current_score: Optional[int] = 0
    test_question_count: Optional[int] = 0
    test_attempts: Optional[int] = 0
    current_test_fact: Optional[str] = None
    test_topic: Optional[str] = None
    current_test_hash: Optional[str] = None
    expected_answer: Optional[str] = None
    
    correct_questions_by_hash: Optional[Dict[str, List[str]]] = Field(default_factory=dict)

    # --- Progress ---
    mastered_hashes: Optional[List[str]] = Field(default_factory=list)
    
    # Now Python knows exactly what the reducer is!
    history: Annotated[
        Optional[List[Dict[str, str]]], 
        token_capped_history_reducer
    ] = Field(default_factory=list)

    # --- Validator stays at the bottom of the class ---
    @field_validator("history", mode="before")
    def normalize_history(cls, history):
        if history is None:
            return []
        if not isinstance(history, list):
            raise TypeError("history must be a list")

        normalized = []
        for item in history:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            text = item.get("text")
            if role is None and text is None:
                continue
            normalized.append({
                "role": str(role) if role is not None else "",
                "text": str(text) if text is not None else ""
            })
        return normalized