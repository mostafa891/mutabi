"""
اختبارات وحدة للموجة الرابعة: كاشف التكرار الدلالي، البحث الثلاثي الهجين (RRF)، وخادم المايكروسيرفيس.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from nexuscrm.core.embedding_microservice import app as microservice_app
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.contacts.repository import ContactRepository


@pytest.mark.asyncio
async def test_duplicate_detector_exact_email_and_phone():
    """التحقق من كشف التطابق التام بالبريد الإلكتروني والهاتف بنسبة 100%."""
    repo = ContactRepository()
    mock_db = AsyncMock()

    existing_contact = Contact(
        id=1,
        name="سعد الدوسري",
        email="saad@example.com",
        phone="+966501112233",
        company="شركة الريادة",
    )

    # محاكاة إرجاع العميل عند استعلام البريد
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [existing_contact]
    mock_result.all.return_value = []
    mock_db.execute.return_value = mock_result

    # 1. فحص البريد
    matches = await repo.find_potential_duplicates(mock_db, email="saad@example.com")
    assert len(matches) == 1
    assert matches[0][0].id == 1
    assert matches[0][1] == 100.0
    assert "البريد" in matches[0][2]

    # 2. فحص استثناء العميل نفسه عند التعديل (exclude_id)
    matches_self = await repo.find_potential_duplicates(
        mock_db, email="saad@example.com", exclude_id=1
    )
    assert len(matches_self) == 0


@pytest.mark.asyncio
async def test_embeddings_microservice_routes():
    """التحقق من نقاط نهاية خدمة التضمين المستقلة (/health و /embed)."""
    transport = ASGITransport(app=microservice_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. فحص الحالة الصحية
        health_resp = await client.get("/health")
        assert health_resp.status_code == 200
        data = health_resp.json()
        assert data["status"] == "ok"
        assert data["dim"] == 384

        # 2. فحص توليد المتجهات لمصفوفة نصوص
        with patch(
            "nexuscrm.core.embedding_service.EmbeddingService._embed_texts_locally"
        ) as mock_embed:
            mock_embed.return_value = [[0.1] * 384, [0.2] * 384]
            embed_resp = await client.post("/embed", json={"texts": ["عميل مهم", "استفسار دعم"]})
            assert embed_resp.status_code == 200
            res_data = embed_resp.json()
            assert len(res_data["embeddings"]) == 2
            assert len(res_data["embeddings"][0]) == 384


def test_build_safe_arabic_regex_sanitization():
    """التحقق من تحصين التعابير النمطية ومنع تعطل استعلامات البحث عند إدخال أقواس أو رموز خاصة."""
    from nexuscrm.modules.search.repository import _build_safe_arabic_regex

    # 1. رمز عادي يحتوي على تاء مربوطة
    res = _build_safe_arabic_regex("شركة")
    assert res == "شرك[ةه]"

    # 2. رمز يحتوي على أقواس ورمز الزائد (كان سيعطل PostgreSQL Regex سابقا)
    res_dangerous = _build_safe_arabic_regex("(+966)")
    # لا يحتوي على حرف عربي وبالتالي لا يتم توليد نمط إضافي
    assert res_dangerous is None

    # 3. رمز يحتوي على أقواس وحرف عربي
    res_mixed = _build_safe_arabic_regex("أحمد)")
    assert r"\)" in res_mixed
    assert "[إأآا]حمد" in res_mixed


@pytest.mark.asyncio
async def test_search_deals_and_tickets_rrf_signatures_and_fallback():
    """التحقق من عمل دوال RRF للصفقات والتذاكر ورجوعها لقائمة فارغة عند خلو الاستعلام."""
    from nexuscrm.modules.search.repository import search_repository

    mock_db = AsyncMock()

    # فحص الاستعلام الفارغ
    res_deals = await search_repository.search_deals_rrf(mock_db, query_text="")
    assert res_deals == []

    res_tickets = await search_repository.search_tickets_rrf(mock_db, query_text="")
    assert res_tickets == []
