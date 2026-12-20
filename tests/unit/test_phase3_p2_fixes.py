"""
اختبارات التحقق الصارمة لإصلاحات المرحلة 3 (P2 Architecture & Performance Verification).
يغطي هذا الملف:
1. اختبارات التدفق المتدفق لملفات CSV (Chunked Streaming).
2. اختبارات تطهير خلايا الـ CSV المتدفقة لمنع حقن المعادلات (Formula Injection).
"""

from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.contacts.schemas import ContactFilter
from nexuscrm.modules.contacts.service import ContactService


@pytest.mark.asyncio
async def test_stream_contacts_csv_yields_bom_header_and_data():
    """التحقق من أن stream_contacts_csv يبث الـ BOM والترويسة ثم السطور المتدفقة دون حجز الذاكرة."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_repo = AsyncMock()

    c1 = Contact(
        id=1,
        name="خالد السعيد",
        company="شركة الأفق",
        phone="+966500000001",
        email="khaled@example.com",
        stage=ContactStage.QUALIFIED,
        priority="high",
    )
    c1._total_deals_value = Decimal("45000.00")
    c1._active_deals_count = 2

    # محاكاة دفعات البحث
    mock_repo.search.side_effect = [
        ([c1], 1),  # الدفعة الأولى
        ([], 1),  # نهاية النتائج
    ]

    service = ContactService(contact_repo=mock_repo)

    chunks = []
    filter_params = ContactFilter()
    async for chunk in service.stream_contacts_csv(mock_db, filter_params, chunk_size=500):
        chunks.append(chunk)

    assert len(chunks) >= 2
    # الجزئية الأولى تحوي BOM وترويسة الأعمدة
    assert chunks[0].startswith("\ufeff")
    assert "المعرف,اسم العميل,الشركة" in chunks[0]

    # الجزئية الثانية تحوي بيانات العميل
    assert "خالد السعيد" in chunks[1]
    assert "45000.00" in chunks[1]


@pytest.mark.asyncio
async def test_stream_contacts_csv_sanitizes_formula_injection():
    """التحقق من تعقيم الحقول التي تبدأ برموز خطرة (=, +, -, @) أثناء التدفق لمنع CSV Injection."""
    mock_db = AsyncMock(spec=AsyncSession)
    mock_repo = AsyncMock()

    malicious_contact = Contact(
        id=2,
        name="=cmd|'/C calc'!A0",
        company="+ExploitCorp",
        phone="@966500000002",
        email="evil@example.com",
        stage=ContactStage.LEAD,
    )
    malicious_contact._total_deals_value = Decimal("0.00")
    malicious_contact._active_deals_count = 0

    mock_repo.search.side_effect = [
        ([malicious_contact], 1),
        ([], 1),
    ]

    service = ContactService(contact_repo=mock_repo)

    chunks = []
    filter_params = ContactFilter()
    async for chunk in service.stream_contacts_csv(mock_db, filter_params, chunk_size=500):
        chunks.append(chunk)

    data_chunk = chunks[1]
    # التأكد من استباق الرموز الخطرة بعلامة اقتباس مفردة '
    assert "'=cmd|'/C calc'!A0" in data_chunk
    assert "'+ExploitCorp" in data_chunk
    assert "'@966500000002" in data_chunk
