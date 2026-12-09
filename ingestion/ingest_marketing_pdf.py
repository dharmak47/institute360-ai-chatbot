import hashlib
import sys
from pathlib import Path

import requests
from pypdf import PdfReader

BASE_DIR = Path(__file__).resolve().parent.parent

PDF_PATH = BASE_DIR / "docs" / "Institute360_Chatbot_Knowledge_Base.pdf"

OLLAMA_URL = "http://localhost:11434"
QDRANT_URL = "http://localhost:6333"

EMBEDDING_MODEL = "nomic-embed-text:latest"
COLLECTION_NAME = "institute360_marketing_knowledge"

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 150
BATCH_SIZE = 20

SOURCE_NAME = PDF_PATH.name


def extract_pdf_pages():
    print("\n[1/5] Extracting PDF text...")

    if not PDF_PATH.exists():
        raise FileNotFoundError(f"PDF not found: {PDF_PATH}")

    reader = PdfReader(str(PDF_PATH))
    pages = []

    for page_number, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        text = " ".join(text.split())

        if text:
            pages.append({
                "page": page_number,
                "text": text
            })

    if not pages:
        raise ValueError("No extractable text found in the PDF.")

    print(f"Extracted text from {len(pages)} pages.")
    return pages


def split_into_chunks(pages):
    print("\n[2/5] Splitting text into chunks...")

    chunks = []
    step = CHUNK_SIZE - CHUNK_OVERLAP

    for page in pages:
        text = page["text"]

        for start in range(0, len(text), step):
            chunk_text = text[start:start + CHUNK_SIZE].strip()

            if len(chunk_text) < 30:
                continue

            chunk_number = len(chunks)

            chunks.append({
                "text": chunk_text,
                "page": page["page"],
                "chunk_number": chunk_number
            })

    print(f"Created {len(chunks)} chunks.")
    return chunks


def generate_embedding(text):
    response = requests.post(
        f"{OLLAMA_URL}/api/embed",
        json={
            "model": EMBEDDING_MODEL,
            "input": text
        },
        timeout=120
    )

    response.raise_for_status()

    data = response.json()
    embeddings = data.get("embeddings", [])

    if not embeddings:
        raise ValueError("Ollama returned no embedding.")

    vector = embeddings[0]

    if len(vector) != 768:
        raise ValueError(
            f"Expected 768 dimensions, received {len(vector)}."
        )

    return vector


def create_point_id(chunk):
    identity = (
        f"{SOURCE_NAME}|"
        f"{chunk['page']}|"
        f"{chunk['chunk_number']}|"
        f"{chunk['text']}"
    )

    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()

    return (
        f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-"
        f"{digest[16:20]}-{digest[20:32]}"
    )


def store_chunks(chunks):
    print("\n[3/5] Generating embeddings and storing in Qdrant...")

    total = len(chunks)

    for batch_start in range(0, total, BATCH_SIZE):
        batch = chunks[batch_start:batch_start + BATCH_SIZE]
        points = []

        for chunk in batch:
            vector = generate_embedding(chunk["text"])

            points.append({
                "id": create_point_id(chunk),
                "vector": vector,
                "payload": {
                    "text": chunk["text"],
                    "source": SOURCE_NAME,
                    "file_name": SOURCE_NAME,
                    "page": chunk["page"],
                    "chunk_number": chunk["chunk_number"],
                    "document_type": "Institute360 marketing knowledge"
                }
            })

        response = requests.put(
            f"{QDRANT_URL}/collections/{COLLECTION_NAME}/points?wait=true",
            json={"points": points},
            timeout=180
        )

        response.raise_for_status()

        completed = min(batch_start + len(batch), total)
        print(f"Stored {completed}/{total} chunks.")

    print("All chunks stored successfully.")


def verify_collection():
    print("\n[4/5] Verifying Qdrant collection...")

    response = requests.get(
        f"{QDRANT_URL}/collections/{COLLECTION_NAME}",
        timeout=30
    )

    response.raise_for_status()

    result = response.json()["result"]

    print(f"Collection: {COLLECTION_NAME}")
    print(f"Status: {result['status']}")
    print(f"Stored points: {result['points_count']}")


def main():
    print("=" * 60)
    print("INSTITUTE360 MARKETING PDF INGESTION")
    print("=" * 60)

    requests.get(
        f"{OLLAMA_URL}/api/tags",
        timeout=30
    ).raise_for_status()

    collection_response = requests.get(
        f"{QDRANT_URL}/collections/{COLLECTION_NAME}",
        timeout=30
    )
    collection_response.raise_for_status()

    collection = collection_response.json()["result"]
    vector_size = collection["config"]["params"]["vectors"]["size"]

    if vector_size != 768:
        raise ValueError(
            f"Expected Qdrant vector size 768, got {vector_size}"
        )

    models = requests.get(
        f"{OLLAMA_URL}/api/tags",
        timeout=30
    ).json().get("models", [])

    available_models = [model["name"] for model in models]

    if EMBEDDING_MODEL not in available_models:
        raise RuntimeError(
            f"Embedding model {EMBEDDING_MODEL} is not available."
        )

    pages = extract_pdf_pages()
    chunks = split_into_chunks(pages)

    if not chunks:
        raise ValueError("No chunks were generated.")

    store_chunks(chunks)
    verify_collection()

    print("\n[5/5] INGESTION COMPLETED SUCCESSFULLY")
    print(f"Source PDF: {SOURCE_NAME}")
    print(f"Pages processed: {len(pages)}")
    print(f"Chunks processed: {len(chunks)}")
    print(f"Collection: {COLLECTION_NAME}")
    print("=" * 60)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"\nINGESTION FAILED: {error}")
        sys.exit(1)

