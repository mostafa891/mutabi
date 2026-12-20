# -----------------------------------------------------------------------------
# Stage 1: Build & Dependency Resolution via Astral uv
# -----------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS builder

# تثبيت أداة uv الرسمية فائقة السرعة
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

# نسخ ملفات تعريف الحزم أولاً للاستفادة القصوى من Docker Layer Caching
COPY pyproject.toml uv.lock ./

# تثبيت حزم الإنتاج المعزولة في بيئة .venv نظيفة
RUN uv sync --frozen --no-install-project --no-dev

# نسخ كود المشروع وتثبيت الحزمة بالكامل
COPY . .
RUN uv sync --frozen --no-dev

# -----------------------------------------------------------------------------
# Stage 2: Final Minimal Runtime Image
# -----------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runner

COPY --from=builder /bin/uv /bin/uv

WORKDIR /app

# إنشاء مستخدم ونظام صلاحيات غير جذري (Non-root user)
RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g appgroup -s /bin/bash -m appuser

# نسخ البيئة البرمجية من الـ builder
COPY --from=builder --chown=appuser:appgroup /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FASTEMBED_CACHE_PATH="/app/model_cache" \
    LITELLM_LOCAL_MODEL_COST_MAP="true"

# إنشاء مجلدات الكاش والرفع وتعيين الصلاحيات للمستخدم غير الجذري
RUN mkdir -p /app/model_cache /app/src/nexuscrm/static/uploads/avatars && \
    chown -R appuser:appgroup /app/model_cache /app/src/nexuscrm/static/uploads

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn nexuscrm.main:app --host 0.0.0.0 --port 8000 --workers ${UVICORN_WORKERS:-2} --proxy-headers --forwarded-allow-ips ${FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}"]
