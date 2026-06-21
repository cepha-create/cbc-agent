from langchain_classic import hub 
from dotenv import load_dotenv
load_dotenv()

# Classifiers
TESTING_CLASSIFY_PROMPT = hub.pull("testing_classify_v1")
LEARNING_CLASSIFY_PROMPT = hub.pull("learning_classify_v2")


# Core Content Nodes
GENERATE_ANSWER_PROMPT = hub.pull("generate_answer_v1")
GENERATE_QUESTION_PROMPT = hub.pull("generate_question_v1")

# Interaction & Tutoring
CHECK_ANSWER_PROMPT = hub.pull("check_answer_v2")
HINT_PROMPT = hub.pull("hint_v1")
CASUAL_HANDLER_PROMPT = hub.pull("casual_handler_v1")
DECISION_PROMPT = hub.pull("decision_v1")