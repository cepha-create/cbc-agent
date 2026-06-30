import os
from dotenv import load_dotenv
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_community.vectorstores import SupabaseVectorStore
from my_agent.auth.supabase_client import supabase as supabase_client

load_dotenv()

class DBConfig:
    def __init__(self):
        # Reuse the existing sync Supabase client instead of creating a
        # third separate instance (supabase_client.py already maintains
        # both a sync and async client) — avoids redundant connection pools.

        self.embeddings = GoogleGenerativeAIEmbeddings(
            # FIX: was "models/gemini-embedding-2" — an invalid/inconsistent
            # combination (that model is referenced without the "models/"
            # prefix in Google's own docs, and additionally expects
            model="models/gemini-embedding-001",
            google_api_key=os.environ.get("GEMINI_API_KEY"),
            # Truncated via Matryoshka representation learning — Google's
            # own recommended sizes are 768/1536/3072. 768 keeps you well
            # under pgvector's 2000-dim limit for ivfflat/hnsw indexes
            # (the full 3072-dim default can't be indexed at all), while
            # preserving most retrieval quality per Google's docs.
            output_dimensionality=768,
        )

        self.vector_store = SupabaseVectorStore(
            client=supabase_client,
            embedding=self.embeddings,
            table_name="documents",
            query_name="match_documents",
        )

        self.supabase = supabase_client

db = DBConfig()