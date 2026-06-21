import os
from langchain_groq import ChatGroq
from dotenv import load_dotenv
load_dotenv()


llm_client = ChatGroq(
    model="openai/gpt-oss-20b",
    api_key=os.environ["GROQ_API_KEY"],
    temperature=0.3,
    reasoning_effort= "low"
)
