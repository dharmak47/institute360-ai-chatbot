import os
import time
from dotenv import load_dotenv
from sentence_transformers import SentenceTransformer
from qdrant_client import QdrantClient
from google import genai

load_dotenv()

COLLECTION = "my_docs"
MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]

embedder = SentenceTransformer("all-MiniLM-L6-v2")
db = QdrantClient(path="qdrant_data")
llm = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))


def search(question, top_k=3):
    qvec = embedder.encode(question).tolist()
    res = db.query_points(COLLECTION, query=qvec, limit=top_k)
    return [p.payload for p in res.points]


def build_prompt(question, chunks):
    context = "\n\n".join(c["text"] for c in chunks)
    return (
        "You are the Institute 360 assistant. Answer using the context below. "
        "If the answer is not in the context, say you do not have that "
        "information and suggest contacting the Institute 360 office. "
        "Reply in the same language as the question.\n\n"
        "Context:\n" + context + "\n\nQuestion: " + question + "\nAnswer:"
    )


def ask_llm(prompt):
    for model in MODELS:
        for _ in range(2):
            try:
                return llm.models.generate_content(model=model, contents=prompt).text
            except Exception as e:
                print("Gemini error (" + model + "):", e)
                time.sleep(1)
    return "The AI is busy right now. Please try again in a minute."


def answer(question):
    question = question.strip()
    if not question:
        return "Please type a question.", []
    chunks = search(question)
    reply = ask_llm(build_prompt(question, chunks))
    sources = sorted({c["source"] for c in chunks})
    return reply, sources


if __name__ == "__main__":
    reply, sources = answer("What courses does Institute 360 offer?")
    print("Answer:", reply)
    print("Sources:", sources)
    db.close()