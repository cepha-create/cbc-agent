import os
from pathlib import Path
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_chroma import Chroma
from langchain_classic.storage import LocalFileStore

class DBConfig:
    def __init__(self):
        # Use DATA_PATH env var on Railway, fall back to local relative path
        data_env = os.environ.get("DATA_PATH")
        if data_env:
            DATA_DIR = Path(data_env)
        else:
            DATA_DIR = Path(__file__).resolve().parents[2] / "data"

        self.CHROMA_PATH = DATA_DIR / "chroma_db"
        self.STORE_PATH  = DATA_DIR / "base64_store"

        self.embeddings = HuggingFaceEmbeddings(model_name="all-MiniLM-L6-v2")

        self.vector_store = Chroma(
            persist_directory=str(self.CHROMA_PATH),
            embedding_function=self.embeddings,
            collection_name="study_vault",
            collection_metadata={"hnsw:space": "cosine"}
        )

        self.byte_store = LocalFileStore(str(self.STORE_PATH))

db = DBConfig()