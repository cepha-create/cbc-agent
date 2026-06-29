from langsmith import Client
from dotenv import load_dotenv
load_dotenv()

client = Client()

def pull(name: str):
    return client.pull_prompt(name)

# Classifiers
TESTING_CLASSIFY_PROMPT  = pull("testing_classify_v1")
LEARNING_CLASSIFY_PROMPT = pull("learning_classify_v2")

# Core Content Nodes
GENERATE_ANSWER_PROMPT   = pull("generate_answer_v1")
GENERATE_QUESTION_PROMPT = pull("generate_question_v1")

# Interaction & Tutoring
CHECK_ANSWER_PROMPT      = pull("check_answer_v2")
HINT_PROMPT              = pull("hint_v1")
CASUAL_HANDLER_PROMPT    = pull("casual_handler_v1")
DECISION_PROMPT          = pull("decision_v1")
