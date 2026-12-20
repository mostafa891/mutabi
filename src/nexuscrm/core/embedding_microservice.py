"""
Standalone FastEmbed microservice (port 8001).
Accepts texts via `POST /embed` and returns 384-dimensional vectors,
isolating memory usage and ONNX Runtime overhead from the main API server.
"""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from nexuscrm.core.embedding_service import EmbeddingService

app = FastAPI(title="Mutabi Embeddings Microservice", version="1.0.0")


class EmbedRequest(BaseModel):
    texts: list[str]


class EmbedResponse(BaseModel):
    embeddings: list[list[float]]


@app.get("/health")
async def health_check():
    return {
        "status": "ok",
        "model": EmbeddingService.DEFAULT_MODEL,
        "dim": EmbeddingService.VECTOR_DIM,
    }


@app.post("/embed", response_model=EmbedResponse)
async def generate_embeddings(req: EmbedRequest):
    if not req.texts:
        return EmbedResponse(embeddings=[])
    try:
        # استدعاء التنفيذ المحلي مباشرة لتجنب التكرار الحلقي
        import asyncio

        vectors = await asyncio.to_thread(EmbeddingService._embed_texts_locally, req.texts)
        return EmbedResponse(embeddings=vectors)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
