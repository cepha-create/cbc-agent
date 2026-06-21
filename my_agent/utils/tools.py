from typing import List, Optional, Dict, Any
from my_agent.utils.db import db
import base64
import asyncio
import random



async def retrieve_textbook(query: str, subject: str, grade: str) -> list:
    #--- THE FILTER ---#
    search_filter = {
        "$and": [
            {"subject": {"$eq": subject}},
            {"grade": {"$eq": grade}}
            ]
        }
    #--- THE RETIREVER ---#
    retriever =  db.vector_store.as_retriever(
        search_type= 'mmr',
        search_kwargs= {
            'k':3,
            'fetch_k': 20,
            'lambda_mult': 0.5,
            'filter': search_filter
        }
    )
    #--- DECIDER HANDOFF ---#
    try:

        docs = await retriever.ainvoke(query)
        return [
            {
                'content': doc.page_content,
                'img_id': doc.metadata.get('img_id'),
                'grade': doc.metadata.get('grade'),
                'subject': doc.metadata.get('subject')
            }
            for doc in docs
        ]

    except Exception as e:
        print(f"❌ Async Search Error: {e}")
        return []

async def get_textbook_img(documents: list) -> dict:
    #--- GET THE 1ST img IN LIST ---#
    if not documents:
        return None
    
    top_doc = documents[0]
    img_id = top_doc.get('img_id')

    if not img_id:
        return None

    #--- FETCH FROM BYTE-STORE ---#
    results = await db.byte_store.amget([img_id])
    raw_img = results[0]

    if raw_img:
        img_string = base64.b64encode(raw_img).decode('utf-8')
        return{
            'img':img_string
        }
    return None

async def pick_textbook_fact(query:str, subject:str, grade:str, mastered_hashes:List[str]) -> Optional[Dict[str, Any]]:
    # 1. METADATA FILTERING
    filter_list = [
        {"subject": {"$eq": subject}},
        {"grade": {"$eq": grade}}
    ]
    if mastered_hashes:
        filter_list.append({"img_id": {"$nin": mastered_hashes}})
    
    search_filter = {"$and": filter_list}

    # 2. RETRIEVER
    retriever = db.vector_store.as_retriever(
        search_type="similarity_score_threshold",
        search_kwargs={
            "k": 5, 
            "score_threshold":0.5,
            "filter": search_filter
        }
    )

    try:
        # 3. ASYNC EXECUTION
        docs = await retriever.ainvoke(query)

        if not docs:
            return None

        # 4. SHUFFLE & PICK
        selected_doc = random.choice(docs)

        return {
            "content": selected_doc.page_content,
            "img_id": selected_doc.metadata.get("img_id")
        }

    except Exception as e:
        print(f"❌ Fact Retrieval Error: {e}")
        return None


async def test_workflow():
    print("\n🚀 Starting Nairobi Study Hub: Fact Picker Test...")
    
    # 1. Setup Test Parameters
    test_query = "start test on diffusion"
    test_subject = "science"
    test_grade = "grade8"
    
    # Mocking mastered hashes: 
    # If you have a specific img_id you want to skip, add it to this list.
    mastered_hashes = []
    
    print(f"🔍 Topic: '{test_query}' | Subject: {test_subject} | Grade: {test_grade}")
    print(f"🚫 Excluding {len(mastered_hashes)} mastered facts.")

    # 2. Test the New Fact Picker
    fact_result = await pick_textbook_fact(test_query, test_subject, test_grade, mastered_hashes)
    
    if not fact_result:
        print("⚠️ No fact found. Either the DB is empty or all facts are mastered.")
        return

    print("\n✅ Successfully Picked a Fact:")
    print(f"📌 Topic identified as: {fact_result['topic']}")
    print(f"🆔 Fact Hash (img_id): {fact_result['img_id']}")
    print(f"📝 Content Snippet: {fact_result['content'][:100]}...")

    # 3. Test Image Integration (using the result from the picker)
    # We wrap it in a list to match your get_textbook_img requirements
    print("\n🖼️ Attempting to fetch the associated image...")
    img_data = await get_textbook_img([fact_result])
    
    if img_data and img_data.get('img'):
        b64_preview = img_data['img'][:50]
        print(f"✅ Image Bytes Found! Base64 Preview: {b64_preview}...")
        print(f"📊 Total Image Data Size: {len(img_data['img'])} characters.")
    else:
        print("❌ Image fetch failed for this fact.")

    # --- PRO TIP: RUNNING A SECOND TEST ---
    # To test the 'Mastery' exclusion, add the hash we just found to the list
    print("\n🔄 Running exclusion test...")
    new_mastered = [fact_result['img_id']]
    second_fact = await pick_textbook_fact(test_query, test_subject, test_grade, new_mastered)
    
    if second_fact and second_fact['img_id'] != fact_result['img_id']:
        print(f"🎯 Success! The second search skipped the first fact and found: {second_fact['img_id']}")
    elif second_fact:
        print("⚠️ Warning: The filter did not skip the mastered hash.")
    else:
        print("ℹ️ No other facts available for this topic.")

if __name__ == "__main__":
    try:
        asyncio.run(test_workflow())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"💀 Test failed with error: {e}")
    


    