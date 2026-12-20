import asyncio
import socket
import threading
import time
from collections.abc import Generator
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import BrowserContext, Page
from sqlalchemy import select

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.main import app
from nexuscrm.modules.auth.models import User, UserRole

BASE_URL = "http://127.0.0.1:8008"
ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)


def _find_available_test_port() -> int:
    """البحث عن منفذ متاح تلقائياً لتشغيل خادم الاختبار وتفادي تعارض المنفذ 8000 المحجوز."""
    for port in [8008, 8009, 8088, 8888]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session", autouse=True)
def live_server():
    """تشغيل خادم محلي تلقائياً لاختبارات المتصفح E2E إذا لم يكن قيد التشغيل بالفعل."""
    global BASE_URL

    is_already_running = False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        is_already_running = s.connect_ex(("127.0.0.1", 8008)) == 0

    if is_already_running:
        BASE_URL = "http://127.0.0.1:8008"
        yield BASE_URL
        return

    port = _find_available_test_port()
    BASE_URL = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    start_time = time.time()
    while time.time() - start_time < 10:
        if server.started:
            break
        time.sleep(0.1)

    yield BASE_URL

    server.should_exit = True
    thread.join(timeout=3)


@pytest.fixture(scope="session")
def base_url(live_server: str) -> str:
    """الرابط الأساسي لخادم الاختبار."""
    return live_server


@pytest.fixture(scope="session")
def browser_type_launch_args() -> dict:
    """
    تكوين تشغيل المتصفح بأخف استهلاك ممكن للموارد:
    - وضع بدون واجهة (Headless) افتراضياً.
    - تعطيل تسريع GPU وذاكرة المشتركة لتفادي استهلاك الرام والتعليق.
    """
    return {
        "headless": True,
        "args": [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-setuid-sandbox",
        ],
    }


@pytest.fixture(scope="session")
def browser_context_args() -> dict:
    """إعدادات سياق المتصفح القياسية بحجم شاشة مناسب ودعم اللغة العربية."""
    return {
        "viewport": {"width": 1280, "height": 800},
        "locale": "ar-SA",
        "timezone_id": "Asia/Riyadh",
    }


@pytest.fixture(scope="session")
def admin_user_id() -> int:
    """الحصول على معرف مدير النظام عبر محرك معزول لتفادي تضارب الـ Event Loop."""
    import concurrent.futures

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    async def fetch():
        eng = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
        sm = async_sessionmaker(eng, expire_on_commit=False)
        async with sm() as session:
            stmt = (
                select(User.id)
                .where(User.role == UserRole.ADMIN, User.is_active.is_(True))
                .limit(1)
            )
            uid = (await session.execute(stmt)).scalar_one_or_none()
            if not uid:
                new_admin = User(
                    email="admin_e2e_session@nexuscrm.com",
                    hashed_password=hash_password("AdminPass123!"),
                    full_name="مدير الاختبارات",
                    role=UserRole.ADMIN,
                    is_active=True,
                )
                session.add(new_admin)
                await session.commit()
                uid = new_admin.id
        await eng.dispose()
        return uid

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(lambda: asyncio.run(fetch())).result()
    except Exception:
        # قيمة احتياطية آمنة في حال عدم توفر خادم قاعدة البيانات الخارجي
        return 1


@pytest.fixture
def auth_token(admin_user_id: int) -> str:
    """توليد رمز JWT صالح لمدير النظام لتفادي قيود الـ Rate Limiter أثناء اختبارات الشاشات."""
    return create_access_token(subject=admin_user_id)


@pytest.fixture
def authenticated_context(
    context: BrowserContext,
    auth_token: str,
    base_url: str,
) -> BrowserContext:
    """تجهيز سياق متصفح يحمل HttpOnly Cookie لمصادقة المستخدم مسبقاً."""
    context.add_cookies(
        [
            {
                "name": settings.COOKIE_NAME,
                "value": auth_token,
                "url": base_url,
            }
        ]
    )
    return context


@pytest.fixture
def authed_page(authenticated_context: BrowserContext) -> Generator[Page, None, None]:
    """صفحة متصفح مصادقة وجاهزة للتفاعل مع الواجهات المحمية."""
    page = authenticated_context.new_page()
    try:
        yield page
    finally:
        page.close()


@pytest.fixture
def authenticated_page(authed_page: Page) -> Page:
    """اسم بديل (alias) متوافق مع كافة صيغ اختبارات المتصفح."""
    return authed_page
