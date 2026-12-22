
import io
import uuid
import logging

from pypdf import PdfReader
from docx import Document
from qdrant_client.models import PointStruct

from app.config import COLLECTION_NAME
from app.services.retrieval_service import model, client

logger = logging.getLogger(__name__)


def extract_text(file_bytes: bytes, filename: str) -> str:
    extension = filename.lower().rsplit(".", 1)[-1]

    if extension == "pdf":
        reader = PdfReader(io.BytesIO(file_bytes))
        return "\n".join(
            page.extract_text() or ""
            for page in reader.pages
        )

    elif extension == "docx":
        document = Document(io.BytesIO(file_bytes))
        return "\n".join(
            paragraph.text
            for paragraph in document.paragraphs
            if paragraph.text.strip()
        )

    elif extension == "txt":
        return file_bytes.decode("utf-8-sig")

    raise ValueError("Unsupported file format")


def split_into_chunks(text: str, chunk_size: int = 1000):
    text = text.strip()

    return [
        text[i:i + chunk_size]
        for i in range(0, len(text), chunk_size)
        if text[i:i + chunk_size].strip()
    ]


def upload_document(file_bytes: bytes, filename: str):
    text = extract_text(file_bytes, filename)

    if not text.strip():
        raise ValueError("No readable text found in the document")

    chunks = split_into_chunks(text)

    document_id = str(uuid.uuid4())
    points = []

    for index, chunk in enumerate(chunks):
        embedding = model.encode(chunk).tolist()

        points.append(
            PointStruct(
                id=str(uuid.uuid4()),
                vector=embedding,
                payload={
                    "text": chunk,
                    "source": filename,
                    "document_id": document_id,
                    "chunk_index": index
                }
            )
        )

    client.upsert(
        collection_name=COLLECTION_NAME,
        points=points,
        wait=True
    )

    logger.info(
        "Uploaded %s successfully. Stored %d chunks.",
        filename,
        len(points)
    )

    return {
        "message": "Document uploaded successfully",
        "filename": filename,
        "document_id": document_id,
        "chunks_stored": len(points)
    }
