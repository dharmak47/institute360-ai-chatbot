import os
import re
import uuid
import logging
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import Flask, request, jsonify
from flask_cors import CORS
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
CORS(app)

PORT = int(os.getenv("PORT", 5000))

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
QDRANT_URL = os.getenv("QDRANT_URL", "http://127.0.0.1:6333")

GENERATION_MODEL = os.getenv("MODEL", "qwen2.5:3b")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "nomic-embed-text:latest")

COLLECTION_NAME = "institute360_marketing_knowledge"

VECTOR_SIZE = 768
TOP_K = 5
MIN_SCORE = 0.30


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.get("/api/health")
def health_check():
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            ollama_future = executor.submit(
                requests.get, f"{OLLAMA_URL}/api/tags"
            )
            qdrant_future = executor.submit(
                requests.get,
                f"{QDRANT_URL}/collections/{COLLECTION_NAME}"
            )

            ollama_response = ollama_future.result()
            qdrant_response = qdrant_future.result()

        ollama_ok = ollama_response.ok
        qdrant_ok = qdrant_response.ok

        status_code = 200 if ollama_ok and qdrant_ok else 503

        return jsonify({
            "status": "ok" if ollama_ok and qdrant_ok else "degraded",
            "provider": "ollama",
            "model": GENERATION_MODEL,
            "embedding_model": EMBEDDING_MODEL,
            "qdrant_collection": COLLECTION_NAME,
            "ollama": ollama_ok,
            "qdrant": qdrant_ok
        }), status_code

    except Exception as error:
        return jsonify({
            "status": "error",
            "error": str(error)
        }), 503


# --------------------------------------------------
# GENERATE QUESTION EMBEDDING
# --------------------------------------------------

def generate_embedding(text):
    response = requests.post(
        f"{OLLAMA_URL}/api/embed",
        headers={"Content-Type": "application/json"},
        json={
            "model": EMBEDDING_MODEL,
            "input": text
        }
    )

    if not response.ok:
        raise Exception("Ollama embedding generation failed.")

    data = response.json()
    embeddings = data.get("embeddings") or []
    vector = embeddings[0] if embeddings else None

    if not isinstance(vector, list) or len(vector) != VECTOR_SIZE:
        raise Exception(
            f"Invalid embedding dimensions. Expected {VECTOR_SIZE}."
        )

    return vector


# --------------------------------------------------
# SEARCH QDRANT
# --------------------------------------------------

def search_qdrant(vector):
    response = requests.post(
        f"{QDRANT_URL}/collections/{COLLECTION_NAME}/points/search",
        headers={"Content-Type": "application/json"},
        json={
            "vector": vector,
            "limit": TOP_K,
            "with_payload": True,
            "with_vector": False,
            "score_threshold": MIN_SCORE
        }
    )

    if not response.ok:
        raise Exception("Qdrant document retrieval failed.")

    data = response.json()
    return data.get("result") or []


# --------------------------------------------------
# RETRIEVE RELEVANT DOCUMENT CHUNKS
# --------------------------------------------------

def retrieve_relevant_results(question):
    print("Retrieving:", question)

    vector = generate_embedding(question)
    results = search_qdrant(vector)

    return [
        item for item in results
        if item.get("score", 0) >= MIN_SCORE
        and isinstance((item.get("payload") or {}).get("text"), str)
        and (item.get("payload") or {}).get("text", "").strip()
    ]


# --------------------------------------------------
# BUILD CONTEXT FROM PDF CHUNKS
# --------------------------------------------------

def build_context(results):
    context_parts = []

    for index, item in enumerate(results):
        payload = item.get("payload") or {}

        context_parts.append(
            f"""
SOURCE {index + 1}
Document: {payload.get('file_name') or payload.get('source') or 'Unknown'}
Page: {payload.get('page') if payload.get('page') is not None else 'Unknown'}
Chunk: {payload.get('chunk_number') if payload.get('chunk_number') is not None else 'Unknown'}
Content:
{payload.get('text', '')}
"""
        )

    return "\n\n".join(context_parts)


# --------------------------------------------------
# DETECT MIXED FEATURES + PRICING QUESTIONS
# --------------------------------------------------

def is_mixed_feature_pricing_question(question):
    asks_pricing = bool(re.search(
        r"\b(price|pricing|subscription|monthly charge|monthly charges|monthly cost|monthly fee|cost|how much)\b",
        question,
        re.IGNORECASE
    ))

    asks_features = bool(re.search(
        r"\b(feature|features|functionality|functionalities|capabilities|main functions)\b",
        question,
        re.IGNORECASE
    ))

    return asks_pricing and asks_features


# --------------------------------------------------
# CHECK WHETHER PRICING IS EXPLICITLY UNSPECIFIED
# --------------------------------------------------

def pricing_is_unavailable(context):
    return bool(re.search(
        r"(?:not specified|not provided|not stated|not available)[\s\S]{0,300}(?:pricing|subscription|monthly charges|monthly price|monthly fee)",
        context,
        re.IGNORECASE
    ))


# --------------------------------------------------
# GENERATE ANSWER USING RETRIEVED PDF CONTEXT
# --------------------------------------------------

def generate_answer(question, context):
    system_prompt = f"""
You are the official Institute360 marketing assistant.

Answer the user's question using ONLY the supplied
Institute360 marketing knowledge base context.

STRICT RULES:

1. Use the supplied PDF content as your only factual source.

2. Answer the specific question clearly and directly.

3. Do not invent features, prices, services, statistics,
   contact information, or product capabilities.

4. Do not use unsupported general knowledge as if it
   were confirmed Institute360 information.

5. If the supplied context does not contain the requested
   information, clearly state that it is not specified
   in the Institute360 marketing knowledge base.

6. If the context contains the requested information,
   answer using that information.

7. Do not reject an answer when relevant information
   is available in the context.

8. Do not fabricate information.

9. Answer professionally using bullet points when useful.

INSTITUTE360 KNOWLEDGE BASE CONTEXT:

{context}
"""

    response = requests.post(
        f"{OLLAMA_URL}/api/chat",
        headers={"Content-Type": "application/json"},
        json={
            "model": GENERATION_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt
                },
                {
                    "role": "user",
                    "content": question
                }
            ],
            "stream": False,
            "options": {
                "temperature": 0.1,
                "num_predict": 700
            }
        }
    )

    if not response.ok:
        raise Exception("Ollama answer generation failed.")

    data = response.json()
    message = data.get("message") or {}
    reply = message.get("content")

    if not reply or not reply.strip():
        raise Exception("Ollama returned an empty answer.")

    return reply.strip()


# --------------------------------------------------
# MERGE RESULTS WITHOUT DUPLICATING DOCUMENT CHUNKS
# --------------------------------------------------

def merge_results(*result_groups):
    unique = {}

    for group in result_groups:
        for item in group:
            payload = item.get("payload") or {}
            key = item.get("id")

            if key is None:
                key = (
                    f"{payload.get('file_name')}-"
                    f"{payload.get('page')}-"
                    f"{payload.get('chunk_number')}"
                )

            if key not in unique:
                unique[key] = item

    return list(unique.values())


# --------------------------------------------------
# FORMAT SOURCE INFORMATION
# --------------------------------------------------

def build_sources(results):
    sources = []

    for item in results:
        payload = item.get("payload") or {}

        sources.append({
            "file_name": (
                payload.get("file_name")
                or payload.get("source")
                or "Institute360_Chatbot_Knowledge_Base.pdf"
            ),
            "dataset": COLLECTION_NAME,
            "row_number": payload.get("page")
        })

    return sources


# --------------------------------------------------
# HANDLE MIXED FEATURES + PRICING QUESTIONS
# --------------------------------------------------

def handle_mixed_question(question):
    print("Mixed question detected.")
    print("Separating feature and pricing retrieval.")

    feature_question = "What are the main features of Institute360?"
    pricing_question = (
        "What is the monthly subscription price and monthly charges "
        "for Institute360?"
    )

    # Retrieve each topic independently.
    with ThreadPoolExecutor(max_workers=2) as executor:
        feature_future = executor.submit(
            retrieve_relevant_results, feature_question
        )
        pricing_future = executor.submit(
            retrieve_relevant_results, pricing_question
        )

        feature_results = feature_future.result()
        pricing_results = pricing_future.result()

    print("Feature chunks:", len(feature_results))
    print("Pricing chunks:", len(pricing_results))

    # Generate feature answer independently.
    if feature_results:
        feature_context = build_context(feature_results)
        feature_answer = generate_answer(
            feature_question,
            feature_context
        )
    else:
        feature_answer = (
            "I could not find the main features in the Institute360 "
            "marketing knowledge base."
        )

    # Handle pricing independently.
    if not pricing_results:
        pricing_answer = (
            "Monthly subscription pricing is not specified in the "
            "Institute360 marketing knowledge base."
        )
    else:
        pricing_context = build_context(pricing_results)

        if pricing_is_unavailable(pricing_context):
            pricing_answer = (
                "Monthly subscription pricing is not specified in the "
                "Institute360 marketing knowledge base."
            )
        else:
            generated_pricing_answer = generate_answer(
                pricing_question,
                pricing_context
            )

            if re.search(
                r"could not find|not specified|not provided|not stated|not available",
                generated_pricing_answer,
                re.IGNORECASE
            ):
                pricing_answer = (
                    "Monthly subscription pricing is not specified in "
                    "the Institute360 marketing knowledge base."
                )
            else:
                pricing_answer = generated_pricing_answer

    combined_results = merge_results(
        feature_results,
        pricing_results
    )

    return {
        "reply": (
            f"Main features of Institute360:\n\n{feature_answer}\n\n"
            f"Monthly subscription price:\n\n{pricing_answer}"
        ),
        "sources": build_sources(combined_results)
    }


# --------------------------------------------------
# CHAT API WITH DOCUMENT RAG
# --------------------------------------------------

@app.post("/api/chat")
def chat():
    body = request.get_json(silent=True) or {}
    message = body.get("message")
    session_id = body.get("session_id")

    if (
        not isinstance(message, str)
        or not message.strip()
        or len(message) > 2000
    ):
        return jsonify({
            "success": False,
            "error": (
                "A valid message between 1 and 2000 characters is required."
            )
        }), 400

    question = message.strip()

    current_session_id = (
        session_id
        if isinstance(session_id, str) and session_id.strip()
        else str(uuid.uuid4())
    )

    try:
        print("\n----------------------------------------")
        print("Institute360 RAG Chat")
        print("Question:", question)
        print("Session:", current_session_id)

        # SPECIAL HANDLING FOR MIXED QUESTIONS
        if is_mixed_feature_pricing_question(question):
            print("[SPECIAL] Mixed question processing...")

            result = handle_mixed_question(question)

            return jsonify({
                "success": True,
                "reply": result["reply"],
                "session_id": current_session_id,
                "sources": result["sources"]
            })

        # NORMAL RAG QUESTION PROCESSING
        print("[1/3] Generating question embedding...")

        relevant_results = retrieve_relevant_results(question)

        print("[2/3] Searching Qdrant...")

        if not relevant_results:
            print("No relevant PDF information found.")

            return jsonify({
                "success": True,
                "reply": (
                    "I could not find this information in the "
                    "Institute360 marketing knowledge base."
                ),
                "session_id": current_session_id,
                "sources": []
            })

        print(
            f"Retrieved {len(relevant_results)} relevant chunks."
        )

        context = build_context(relevant_results)

        print("[3/3] Generating grounded answer...")

        reply = generate_answer(question, context)
        sources = build_sources(relevant_results)

        print("Answer generated successfully.")

        return jsonify({
            "success": True,
            "reply": reply,
            "session_id": current_session_id,
            "sources": sources
        })

    except Exception as error:
        print("RAG Chat Error:", str(error))

        return jsonify({
            "success": False,
            "error": str(error) or "Unable to process your question."
        }), 500


# --------------------------------------------------
# START SERVER
# --------------------------------------------------

if __name__ == "__main__":
    print("========================================")
    print("INSTITUTE360 RAG CHATBOT")
    print("========================================")
    print(f"API: http://localhost:{PORT}")
    print(f"Model: {GENERATION_MODEL}")
    print(f"Embedding: {EMBEDDING_MODEL}")
    print(f"Qdrant: {COLLECTION_NAME}")
    print("========================================")

    app.run(host="0.0.0.0", port=PORT)
