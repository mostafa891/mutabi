"""
خدمة المتجهات اللغوية المعزولة (Dedicated Embeddings Microservice).
تطبيق خفيف جداً ومستقل بذاته، يعمل داخل حاوية Docker مخصصة.
يستقبل النصوص عبر HTTP ويولد المتجهات الرياضية (384 أبعاد) دون مشاركة الذاكرة مع تطبيق الـ CRM.
"""

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastembed import TextEmbedding
from pydantic import BaseModel, Field

MODEL_NAME = os.getenv(
    "EMBEDDING_MODEL_NAME", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
CACHE_DIR = os.getenv("FASTEMBED_CACHE_PATH", "/app/model_cache")

# كائن الموديل المعزول في الذاكرة
model: TextEmbedding | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """تحميل الموديل في ذاكرة الحاوية عند الإقلاع وتفريغه عند الإيقاف."""
    global model
    model = TextEmbedding(model_name=MODEL_NAME, cache_dir=CACHE_DIR)
    yield
    model = None


app = FastAPI(
    title="NexusCRM - AI Embeddings Microservice",
    description="Dedicated microservice for multilingual vector embeddings (384-dim)",
    version="1.0.0",
    lifespan=lifespan,
)


class EmbedRequest(BaseModel):
    texts: list[str] = Field(
        ..., min_length=1, description="قائمة النصوص المراد تحويلها إلى متجهات"
    )


class EmbedResponse(BaseModel):
    model: str
    dimension: int
    count: int
    embeddings: list[list[float]]


@app.get("/health")
async def health_check():
    """فحص جاهزية الحاوية والموديل."""
    return {
        "status": "healthy" if model is not None else "initializing",
        "model": MODEL_NAME,
        "dimension": 384,
    }


@app.post("/embed", response_model=EmbedResponse)
async def generate_embeddings(request: EmbedRequest):
    """
    توليد المتجهات لمجموعة نصوص:
    يستقبل JSON: {"texts": ["نص 1", "نص 2"]}
    ويرجع المتجهات الرياضية المطابقة بنسبة أبعاد 384.app = FastAPI(

    """
    if model is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="نموذج التضمين غير جاهز في الذاكرة بعد",
        )

    clean_texts = [t.strip() for t in request.texts if t.strip()]
    if not clean_texts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="قائمة النصوص فارغة بعد التنظيف",
        )

    # توليد المتجهات دفعة واحدة عبر ONNX
    embeddings_gen = model.embed(clean_texts, batch_size=64)
    vectors = [vec.tolist() for vec in embeddings_gen]

    return EmbedResponse(
        model=MODEL_NAME,
        dimension=len(vectors[0]) if vectors else 384,
        count=len(vectors),
        embeddings=vectors,
    )
