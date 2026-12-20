import os
import re
from collections.abc import AsyncGenerator
from contextlib import contextmanager

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from nexuscrm.core.config import settings
from nexuscrm.core.database import get_db, import_all_models
from nexuscrm.core.limiter import limiter
from nexuscrm.core.security import hash_password
from nexuscrm.main import app
from nexuscrm.modules.auth.models import User, UserRole

# ضمان تسجيل جميع الجداول والموديلات مركزياً
import_all_models()


def _resolve_test_database_url() -> str:
    """Resolve an isolated test database URL ending in `_test` to protect dev/demo data."""
    raw_url = os.getenv("TEST_DATABASE_URL") or settings.DATABASE_URL
    match = re.search(r"/([^/?]+)(\?.*)?$", raw_url)
    if not match or match.group(1).endswith("_test"):
        return raw_url
    db_name = match.group(1)
    query_suffix = match.group(2) or ""
    return f"{raw_url[: match.start()]}/{db_name}_test{query_suffix}"


TEST_DATABASE_URL = _resolve_test_database_url()
settings.DATABASE_URL = TEST_DATABASE_URL

# محرك اختبارات معزول يستخدم NullPool لمنع تشارك الاتصالات بين الـ Event Loops الخاصة بـ pytest
test_engine = create_async_engine(
    TEST_DATABASE_URL,
    poolclass=NullPool,
)


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """تفريغ عدادات الـ Rate Limiter تلقائياً قبل وبعد كل اختبار لضمان عدم تداخل الاختبارات."""
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """
    جلسة قاعدة بيانات تجريبية معزولة (Transactional Rollback Strategy).
    يتم تنفيذ كل اختبار داخل Transaction كامل، وبمجرد انتهاء الاختبار
    يتم عمل Rollback كامل؛ مما يضمن بقاء قاعدة البيانات نظيفة 100%.
    """
    try:
        connection = await test_engine.connect()
    except OSError as err:
        pytest.skip(f"PostgreSQL test database is not reachable ({err}); skipping DB test")

    transaction = await connection.begin()
    session = AsyncSession(
        bind=connection,
        expire_on_commit=False,
        autoflush=False,
    )
    try:
        yield session
    finally:
        await session.close()
        if transaction.is_active:
            await transaction.rollback()
        await connection.close()


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """
    عميل HTTP وهمي غير متزامن (httpx.AsyncClient) لإرسال الطلبات مباشرة لـ FastAPI
    مع توجيه الاعتمادات (Dependency Override) إلى جلسة الـ db_session المعزولة.
    """

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client

    app.dependency_overrides.clear()


@pytest.fixture
async def test_user(db_session: AsyncSession) -> User:
    """تجهيز مستخدم تجريبي نشط داخل الـ Transaction للاستخدام في اختبارات تسجيل الدخول والصلاحيات."""
    user = User(
        email="test_tester@nexuscrm.com",
        hashed_password=hash_password("TestSecret123!"),
        full_name="Test User",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@contextmanager
def assert_max_sql_queries(engine, max_queries: int = 6):
    """
    مستمع آلي لاكتشاف ومحاصرة مشكلة استعلامات N+1 في SQLAlchemy.
    إذا نفذ المسار أو الدالة أكثر من max_queries استعلام SQL، يفشل الاختبار تلقائياً.
    """
    queries = []

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _before_cursor_execute)
    try:
        yield queries
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _before_cursor_execute)
        if len(queries) > max_queries:
            formatted = "\n---\n".join(queries[:10])
            pytest.fail(
                f"[N+1 QUERY DETECTED] المسار نفذ {len(queries)} استعلاماً (الحد الأقصى المسموح: {max_queries}):\n{formatted}"
            )


@pytest.fixture(scope="module")
def vcr_config():
    """إعداد VCR لتسجيل الاستجابات الحقيقية مع مسح كافة التوكنات والمفاتيح السرية تلقائياً."""

    def scrub_secret_url(request):
        request.uri = re.sub(r"/bot[0-9]+:[A-Za-z0-9_-]+/", "/botREDACTED_TOKEN/", request.uri)
        return request

    return {
        "filter_headers": ["authorization", "x-api-key", "cookie"],
        "before_record_request": scrub_secret_url,
        "decode_compressed_response": True,
        "record_mode": "once",
    }


async def assert_mailpit_received(to_email: str, subject_contains: str) -> dict:
    """فحص وصول الإيميل الفعلي داخل سيرفر Mailpit الحقيقي عبر الـ API الخاص به."""
    async with httpx.AsyncClient() as mail_client:
        try:
            resp = await mail_client.get("http://localhost:8025/api/v1/messages")
            resp.raise_for_status()
            messages = resp.json().get("messages", [])
            for msg in messages:
                recipients = [r["Address"] for r in msg.get("To", [])]
                if to_email in recipients and subject_contains in msg.get("Subject", ""):
                    return msg
        except Exception as exc:
            raise AssertionError(f"تعذر الاتصال بـ Mailpit API: {exc}") from exc
    raise AssertionError(
        f"لم يصل أي إيميل في Mailpit إلى {to_email} بعنوان يحتوي على '{subject_contains}'"
    )
