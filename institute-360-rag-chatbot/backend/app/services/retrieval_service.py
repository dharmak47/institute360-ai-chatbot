
import asyncio
import logging

from sentence_transformers import SentenceTransformer
from qdrant_client import QdrantClient

from app.config import (
    COLLECTION_NAME,
    EMBEDDING_MODEL_NAME,
    QDRANT_PATH
)


logger = logging.getLogger(__name__)


# =====================================
# CONFIGURATION
# =====================================

RETRIEVAL_LIMIT = 5


# =====================================
# LOAD EMBEDDING MODEL
# =====================================

logger.info("Loading embedding model...")

model = SentenceTransformer(EMBEDDING_MODEL_NAME)


# =====================================
# SHARED QDRANT CLIENT
# =====================================

client = QdrantClient(path=QDRANT_PATH)


# =====================================
# QUESTION EXPANSION
# =====================================

def expand_question(question: str):

    question_lower = question.lower()

    programme_keywords = [
        "undergraduate",
        "under graduate",
        "ug programme",
        "ug program",
        "ug course",
        "degree",
        "engineering branch",
        "courses offered",
        "programs offered",
        "programmes offered"
    ]

    if any(
        keyword in question_lower
        for keyword in programme_keywords
    ):

        return (
            "UNDERGRADUATE PROGRAMMES offered by Rajalakshmi "
            "Institute of Technology RIT: "
            "Computer Science and Engineering CSE, "
            "Artificial Intelligence and Machine Learning AI ML, "
            "Artificial Intelligence and Data Science AI DS, "
            "Computer and Communication Engineering CCE, "
            "Electronics and Communication Engineering ECE, "
            "Mechanical Engineering, Biotechnology, "
            "VLSI Design and Technology, "
            "Computer Science and Business Systems CSBS. "
            + question
        )

    return question


# =====================================
# DOCUMENT RETRIEVAL
# =====================================

def _retrieve_information(
    question: str,
    limit: int = RETRIEVAL_LIMIT
):

    question = expand_question(question)

    # Generate question embedding
    question_embedding = model.encode(
        question
    ).tolist()

    # Search existing Qdrant collection
    results = client.query_points(
        collection_name=COLLECTION_NAME,
        query=question_embedding,
        limit=limit,
        with_payload=True
    )

    retrieved_chunks = []

    for point in results.points:

        payload = point.payload or {}

        text = payload.get("text", "")
        source = payload.get("source", "Unknown document")

        if not text:
            continue

        retrieved_chunks.append({
            "text": text,
            "score": float(point.score or 0),
            "source": source
        })

    logger.info(
        "Retrieved %d chunks for question: %s",
        len(retrieved_chunks),
        question[:100]
    )

    for chunk in retrieved_chunks:

        logger.info(
            "Source: %s | Similarity: %.4f",
            chunk["source"],
            chunk["score"]
        )

    return retrieved_chunks


# =====================================
# ASYNC RETRIEVAL
# =====================================

async def retrieve_information(
    question: str,
    limit: int = RETRIEVAL_LIMIT
):

    try:

        return await asyncio.to_thread(
            _retrieve_information,
            question,
            limit
        )

    except Exception:

        logger.exception(
            "Qdrant retrieval failed"
        )

        raise
