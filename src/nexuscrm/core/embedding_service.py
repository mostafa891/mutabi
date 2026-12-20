"""
Text embedding and semantic vector generation service.
Responsible for:
1. Formatting and generating 384-dimensional semantic vectors for tickets, interactions, contacts, and deals.
2. Supporting the multilingual IBM Granite model (`ibm-granite/granite-embedding-107m-multilingual`).
3. Falling back automatically to `paraphrase-multilingual-MiniLM-L12-v2` if needed.
4. Managing lazy-singleton local model loading and delegating to the embedding microservice when configured.
"""

import logging
import os
import re

import httpx
from fastembed import TextEmbedding
from fastembed.common.model_description import ModelSource, PoolingType

logger = logging.getLogger(__name__)


class EmbeddingService:
    """
    Unified service for generating 384-dimensional semantic text embeddings
    from normalized, prefix-free domain documents.
    """

    DEFAULT_MODEL: str = "ibm-granite/granite-embedding-107m-multilingual"
    FALLBACK_MODEL: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    VECTOR_DIM: int = 384
    _local_model: TextEmbedding | None = None
    _active_model_name: str | None = None

    @classmethod
    def register_granite_custom_model(cls) -> None:
        """Register IBM Granite 107M Multilingual as a custom FastEmbed model if not already registered."""
        try:
            supported = [m["model"] for m in TextEmbedding.list_supported_models()]
            if cls.DEFAULT_MODEL not in supported:
                TextEmbedding.add_custom_model(
                    model=cls.DEFAULT_MODEL,
                    pooling=PoolingType.CLS,
                    normalization=True,
                    sources=ModelSource(hf="ibm-granite/granite-embedding-107m-multilingual"),
                    dim=cls.VECTOR_DIM,
                    model_file="model.onnx",
                    description="IBM Granite 107M Multilingual embedding model",
                    size_in_gb=0.43,
                    additional_files=["sentencepiece.bpe.model"],
                )
                logger.info("تم تسجيل موديل %s بنجاح في FastEmbed", cls.DEFAULT_MODEL)
        except Exception as e:
            logger.warning("تعذر تسجيل موديل IBM Granite كموديل مخصص: %s", e)

    @classmethod
    def get_local_model(cls) -> TextEmbedding:
        """Load the local FastEmbed model once as a lazy singleton, with automatic fallback."""
        if cls._local_model is None:
            env_cache = os.getenv("FASTEMBED_CACHE_PATH")
            if env_cache and (
                os.path.exists(env_cache) or os.path.exists(os.path.dirname(env_cache))
            ):
                cache_dir = env_cache
            else:
                cache_dir = os.path.expanduser("~/.cache/fastembed")
            cls.register_granite_custom_model()

            # محاولة تحميل موديل IBM Granite أولاً
            try:
                logger.info(
                    "جاري محاولة تحميل موديل المتجهات المتطور %s من: %s",
                    cls.DEFAULT_MODEL,
                    cache_dir,
                )
                cls._local_model = TextEmbedding(
                    model_name=cls.DEFAULT_MODEL,
                    cache_dir=cache_dir,
                )
                cls._active_model_name = cls.DEFAULT_MODEL
                logger.info("تم تفعيل موديل المتجهات الأساسي %s بنجاح.", cls.DEFAULT_MODEL)
            except Exception as exc:
                logger.warning(
                    "تعذر تحميل الموديل الأساسي (%s)، جاري الرجوع للموديل الاحتياطي (%s): %s",
                    cls.DEFAULT_MODEL,
                    cls.FALLBACK_MODEL,
                    exc,
                )
                cls._local_model = TextEmbedding(
                    model_name=cls.FALLBACK_MODEL,
                    cache_dir=cache_dir,
                )
                cls._active_model_name = cls.FALLBACK_MODEL
                logger.info("تم تفعيل الموديل الاحتياطي %s بنجاح.", cls.FALLBACK_MODEL)

        return cls._local_model

    # =========================================================================
    # 1. دوال صياغة المستندات الدلالية والتطبيع (Semantic Document Builders)
    # =========================================================================

    @staticmethod
    def normalize_arabic(text: str) -> str:
        """
        Normalize Arabic text to improve semantic embedding recall and matching:
        1. Strip diacritics, tanwin, and shadda.
        2. Remove tatweel/kashida.
        3. Normalize alef/hamza variants to bare alef.
        4. Normalize teh marbuta to heh.
        5. Normalize alef maksura and yeh variants.
        6. Collapse extra whitespace.
        """
        if not text:
            return ""
        # 1. إزالة التشكيل
        text = re.sub(r"[\u064B-\u0652\u0670]", "", text)
        # 2. إزالة التطويل
        text = re.sub(r"\u0640", "", text)
        # 3. توحيد الألفات والهمزات
        text = re.sub(r"[إأآٱ]", "ا", text)
        # 4. توحيد التاء المربوطة
        text = re.sub(r"ة", "ه", text)
        # 5. توحيد الياء والياء المقصورة
        text = re.sub(r"[ىي]", "ي", text)
        return " ".join(text.split()).strip()

    @staticmethod
    def build_ticket_document(
        subject: str, description: str | None = None, priority: str | None = None
    ) -> str:
        """Format a support ticket into a normalized semantic document string."""
        parts = [f"تذكرة دعم: {subject.strip()}"]
        if priority:
            parts.append(f"الأولوية: {priority.strip()}")
        if description and description.strip():
            parts.append(f"التفاصيل: {description.strip()}")

        clean = " - ".join(parts)
        return EmbeddingService.normalize_arabic(clean)

    @staticmethod
    def build_interaction_document(
        raw_text: str,
        summary: str | None = None,
        channel: str | None = None,
        contact_name: str | None = None,
    ) -> str:
        """Format a customer interaction into a normalized semantic document string."""
        parts = []
        if contact_name:
            parts.append(f"العميل: {contact_name.strip()}")
        if channel:
            parts.append(f"القناة: {channel.strip()}")
        if summary and summary.strip():
            parts.append(f"الملخص: {summary.strip()}")
        if raw_text and raw_text.strip():
            parts.append(f"المحتوى: {raw_text.strip()}")

        clean = " - ".join(parts)
        return EmbeddingService.normalize_arabic(clean)

    @staticmethod
    def build_contact_document(
        name: str,
        company: str | None = None,
        job_title: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Format contact profile attributes into a normalized semantic document string."""
        parts = [f"العميل: {name.strip()}"]
        if company and company.strip():
            parts.append(f"الشركة: {company.strip()}")
        if job_title and job_title.strip():
            parts.append(f"المسمى: {job_title.strip()}")
        if notes and notes.strip():
            parts.append(f"ملاحظات: {notes.strip()}")

        clean = " - ".join(parts)
        return EmbeddingService.normalize_arabic(clean)

    @staticmethod
    def build_deal_document(
        title: str,
        value: float | str | None = None,
        currency: str = "SAR",
        stage: str | None = None,
        notes: str | None = None,
        contact_name: str | None = None,
    ) -> str:
        """Format deal attributes into a normalized semantic document string."""
        parts = [f"الصفقة: {title.strip()}"]
        if value:
            parts.append(f"القيمة: {value} {currency}")
        if stage:
            parts.append(f"المرحلة: {stage}")
        if contact_name:
            parts.append(f"العميل: {contact_name}")
        if notes and notes.strip():
            parts.append(f"ملاحظات: {notes.strip()}")

        clean = " - ".join(parts)
        return EmbeddingService.normalize_arabic(clean)

    @staticmethod
    def format_query(query_text: str) -> str:
        """Normalize and trim a search query without adding extraneous prefixes."""
        return EmbeddingService.normalize_arabic(query_text.strip())

    _query_cache: dict[str, list[float]] = {}
    _MAX_CACHE_SIZE: int = 500

    # =========================================================================
    # 2. دوال توليد المتجهات الرياضية (Vector Embeddings Generation)
    # =========================================================================

    @classmethod
    async def embed_query(cls, query_text: str) -> list[float]:
        """Embed a search query into a 384-dimensional vector using an in-memory LRU-style cache."""
        clean = cls.format_query(query_text)
        if not clean:
            return [0.0] * cls.VECTOR_DIM

        if clean in cls._query_cache:
            return cls._query_cache[clean]

        vectors = await cls.embed_texts([clean])
        res = vectors[0]

        # حفظ في الكاش السريع
        if len(cls._query_cache) >= cls._MAX_CACHE_SIZE:
            cls._query_cache.pop(next(iter(cls._query_cache)))
        cls._query_cache[clean] = res
        return res

    @classmethod
    async def embed_document(cls, document_text: str) -> list[float]:
        """Embed a stored document into a 384-dimensional vector."""
        clean = cls.normalize_arabic(document_text)
        vectors = await cls.embed_texts([clean])
        return vectors[0]

    @classmethod
    async def embed_texts(cls, texts: list[str]) -> list[list[float]]:
        """
        Generate embeddings for a batch of texts:
        1. Calls the isolated embedding microservice when `AI_SERVICE_URL` is configured.
        2. Falls back to local FastEmbed execution inside a thread pool to avoid blocking the event loop.
        """
        import asyncio

        ai_service_url = os.getenv("AI_SERVICE_URL")
        if ai_service_url:
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    resp = await client.post(
                        f"{ai_service_url.rstrip('/')}/embed",
                        json={"texts": texts},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        return data.get("embeddings", [])
            except Exception as exc:
                logger.warning(
                    "تعذر الاتصال بحاوية الموديل المعزولة (%s)، الانتقال للتنفيذ المحلي: %s",
                    ai_service_url,
                    exc,
                )

        # التنفيذ المحلي عبر FastEmbed في ThreadPool منفصل لعدم حجب الـ Event Loop
        return await asyncio.to_thread(cls._embed_texts_locally, texts)

    @classmethod
    def _embed_texts_locally(cls, texts: list[str]) -> list[list[float]]:
        """Run FastEmbed inference synchronously on the local CPU."""
        model = cls.get_local_model()
        embeddings_gen = model.embed(texts, batch_size=64)
        return [vec.tolist() for vec in embeddings_gen]
