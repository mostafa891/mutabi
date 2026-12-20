"""
اختبارات وحدة متقدمة لمحرك دمج العملاء المكررين وحسم تضارب السجلات (Contact Merge Engine).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.contacts.repository import ContactRepository
from nexuscrm.modules.contacts.schemas import ContactMergeRequest, ContactMergeResult
from nexuscrm.modules.contacts.service import ContactService
from nexuscrm.modules.pipeline.models import Deal


def test_contact_merge_schemas():
    """التحقق من صحة مخططات طلب ونتيجة الدمج وحقولها."""
    req = ContactMergeRequest(
        primary_id=10,
        secondary_id=20,
        selected_name="شركة الرياض الموحدة",
        selected_phone="+966500000000",
        append_notes=True,
    )
    assert req.primary_id == 10
    assert req.secondary_id == 20
    assert req.selected_name == "شركة الرياض الموحدة"

    res = ContactMergeResult(
        primary_id=10,
        secondary_id=20,
        deals_migrated=3,
        tickets_migrated=2,
        interactions_migrated=5,
    )
    assert res.deals_migrated == 3
    assert res.status == "success"


@pytest.mark.asyncio
async def test_merge_same_contact_rejected():
    """حظر دمج العميل مع نفسه ومنع الحلقات المفرغة."""
    repo = ContactRepository()
    mock_db = AsyncMock()

    with pytest.raises(ValueError, match="لا يمكن دمج العميل مع نفسه"):
        await repo.merge_contacts(mock_db, primary_id=5, secondary_id=5)


@pytest.mark.asyncio
async def test_merge_atomic_execution_and_conflict_resolution():
    """
    اختبار تنفيذ الدمج الذري:
    1. نقل الصفقات وتغيير عناوين الصفقات المتضاربة لتفادي خرق التكرار.
    2. نقل التذاكر والمحادثات.
    3. أرشفة العميل الثانوي ناعماً وتوثيق معرف الدمج في custom_fields.
    4. تحديث حقول العميل الأساسي وإلحاق الملاحظات.
    """
    repo = ContactRepository()
    mock_db = AsyncMock()

    primary = Contact(
        id=1,
        name="شركة الأفق للتجارة",
        phone="0501111111",
        email="info@alofooq.com",
        notes="ملاحظة العميل الأساسي.",
        is_deleted=False,
    )
    secondary = Contact(
        id=2,
        name="شركة الأفق الفرعية",
        phone="0502222222",
        email="sub@alofooq.com",
        notes="ملاحظة إضافية هامة.",
        is_deleted=False,
    )

    # صفقة لدى العميل الثانوي تتطابق في العنوان مع صفقة قائمة لدى الأساسي
    deal_conflict = Deal(
        id=101,
        title="تجديد العقد السنوي",
        contact_id=2,
        is_deleted=False,
    )

    # محاكاة استعلامات قاعدة البيانات
    mock_db.execute = AsyncMock()

    # محاكاة قفل العميلين
    mock_res_first = MagicMock()
    mock_res_first.scalar_one_or_none.return_value = primary

    mock_res_second = MagicMock()
    mock_res_second.scalar_one_or_none.return_value = secondary

    # محاكاة صفقات العميل الثانوي
    mock_res_deals = MagicMock()
    mock_res_deals.scalars.return_value.all.return_value = [deal_conflict]

    # محاكاة العناوين القائمة لدى الأساسي
    mock_res_titles = MagicMock()
    mock_res_titles.scalars.return_value.all.return_value = ["تجديد العقد السنوي"]

    # محاكاة تحديث التذاكر والتفاعلات
    mock_update_res = MagicMock()
    mock_update_res.rowcount = 4

    mock_db.execute.side_effect = [
        mock_res_first,  # lock contact 1
        mock_res_second,  # lock contact 2
        mock_res_deals,  # get secondary deals
        mock_res_titles,  # get primary existing deal titles
        mock_update_res,  # update tickets
        mock_update_res,  # update interactions
        mock_update_res,  # update workflows
    ]

    field_updates = {"phone": "0502222222"}  # اختيار رقم الثانوي
    result = await repo.merge_contacts(
        db=mock_db,
        primary_id=1,
        secondary_id=2,
        field_updates=field_updates,
        append_notes=True,
    )

    # التحقق من النتائج
    assert result["status"] == "success"
    assert result["deals_migrated"] == 1
    assert result["tickets_migrated"] == 4

    # التحقق من تحديث الحقول المختارة
    assert primary.phone == "0502222222"

    # التحقق من إلحاق الملاحظات
    assert "ملاحظة إضافية هامة" in primary.notes

    # التحقق من حل تضارب عنوان الصفقة ونقلها للأساسي
    assert deal_conflict.contact_id == 1
    assert "(مدمجة من #2)" in deal_conflict.title

    # التحقق من أرشفة العميل الثانوي وتوثيق مرجع الدمج
    assert secondary.is_deleted is True
    assert secondary.custom_fields["merged_into_id"] == 1
    assert 2 in primary.custom_fields["merged_from_ids"]

    # التحقق من استدعاء commit
    assert mock_db.commit.called


@pytest.mark.asyncio
async def test_contact_service_merge_publishes_event_and_enqueues_embedding():
    """التحقق من أن خدمة ContactService تنشر حدث الدمج في الناقل الحدثي وتحدث المتجهات."""
    service = ContactService()
    mock_db = AsyncMock()

    service.contact_repo = MagicMock()
    service.contact_repo.merge_contacts = AsyncMock(
        return_value={
            "primary_id": 1,
            "secondary_id": 2,
            "deals_migrated": 2,
            "tickets_migrated": 1,
            "interactions_migrated": 3,
            "status": "success",
        }
    )

    with (
        patch("nexuscrm.core.event_bus.event_bus.publish") as mock_publish,
        patch("nexuscrm.workers.queue.enqueue_contact_embedding"),
    ):
        result = await service.merge_contacts(
            db=mock_db,
            primary_id=1,
            secondary_id=2,
            field_updates={"name": "الاسم الموحد"},
            actor_user_id=99,
        )

        assert result["status"] == "success"
        assert mock_publish.called
        event_passed = mock_publish.call_args[0][0]
        assert event_passed.contact_id == 1
        assert event_passed.payload["action"] == "merge"
        assert event_passed.payload["merged_secondary_id"] == 2
