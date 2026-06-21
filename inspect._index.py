import chromadb
from pathlib import Path

# 1. SETUP PATHS
# This identifies the 'backend' folder and then the 'processed data/chroma_db' folder
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "chroma_db"

print(f"🔍 Accessing database at: {DB_PATH}")

try:
    # 2. INITIALIZE CHROMA
    client = chromadb.PersistentClient(path=str(DB_PATH))
 
    # Get the collection name (must match what you used in ingest.py)
    collection = client.get_collection(name="study_vault")
 
    # 3. FETCH ALL DATA
    # We include documents (the text) and metadatas (subject/grade/id)
    data = collection.get(include=['documents', 'metadatas'])
 
    num_entries = len(data['ids'])
    print(f"📊 Found {num_entries} entries in the vault.")

    # 4. WRITE TO TEXT FILE
    output_file = BASE_DIR / "db_audit.txt"
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(f"--- CHROMA DB AUDIT: {num_entries} TOTAL ENTRIES ---\n")
        f.write(f"Location: {DB_PATH}\n")
        f.write("="*50 + "\n\n")
 
        for i in range(num_entries):
            doc_id = data['ids'][i]
            metadata = data['metadatas'][i]
            content = data['documents'][i]
 
            f.write(f"ENTRY #{i+1}\n")
            f.write(f"🆔 ID: {doc_id}\n")
            f.write(f"📚 SUBJECT: {metadata.get('subject', 'N/A')} | GRADE: {metadata.get('grade', 'N/A')}\n")
            f.write(f"📄 FILE: {metadata.get('file_name', 'Unknown')}\n")
            f.write(f"📝 CONTENT:\n{content}\n")
            f.write("-" * 50 + "\n\n")

    print(f"✨ SUCCESS! Audit report saved to: {output_file}")

except Exception as e:
    print(f"❌ ERROR: Could not read database. {e}")