import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.audit.models import AuditLog
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.csv_schemas import CSVImportRequest, DuplicatePolicy
from nexuscrm.modules.contacts.csv_service import csv_import_service
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal, DealStage
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.repository import ticket_repository


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل HttpOnly Cookie للمستخدم المسجل."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


# =============================================================================
# 1. اختبار تطبيع أرقام الهواتف E.164 ومنع التكرار في استيراد CSV
# =============================================================================
@pytest.mark.asyncio
async def test_csv_import_normalizes_e164_and_prevents_duplicate(db_session: AsyncSession):
    """
    التحقق من أن استيراد CSV يطبع أرقام الهواتف إلى صيغة E.164 الدولية
    ويمنع تكرار العميل المسجل مسبقاً بـ +2010... عند رفع ملف يحتوي على 010...
    """
    # 1. إنشاء عميل مسجل مسبقاً بالصيغة الدولية E.164
    existing = Contact(
        name="عميل قديم مسجل",
        phone="+201012345678",
        email="existing_e164@example.com",
        stage=ContactStage.WON,
        source=ContactSource.MANUAL,
    )
    db_session.add(existing)
    await db_session.commit()

    # 2. تجهيز ملف CSV مؤقت يحتوي على نفس العميل برقم محلي (01012345678)
    temp_file_id = f"{uuid.uuid4().hex}.csv"
    temp_path = csv_import_service.TEMP_UPLOAD_DIR / temp_file_id
    temp_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path.write_text(
        "اسم العميل,رقم الهاتف,البريد الإلكتروني\n"
        "عميل برقم محلي,01012345678,local_phone@example.com\n",
        encoding="utf-8-sig",
    )

    try:
        req = CSVImportRequest(
            temp_file_id=temp_file_id,
            column_mapping={
                "اسم العميل": "name",
                "رقم الهاتف": "phone",
                "البريد الإلكتروني": "email",
            },
            duplicate_policy=DuplicatePolicy.SKIP,
            default_stage=ContactStage.LEAD,
        )

        result = await csv_import_service.process_import(db_session, req)
        await db_session.commit()

        # يجب أن يتم تخطي العميل لأنه مكرر مع السجل القديم بعد التطبيع الدولي
        assert result.skipped_count == 1
        assert result.imported_count == 0

        # التأكد من بقاء سجل واحد فقط بهذا الرقم في قاعدة البيانات
        contacts_query = await db_session.scalars(
            select(Contact).where(Contact.phone == "+201012345678", Contact.is_deleted.is_(False))
        )
        all_contacts = list(contacts_query.all())
        assert len(all_contacts) == 1
        assert all_contacts[0].name == "عميل قديم مسجل"
    finally:
        if temp_path.exists():
            temp_path.unlink()


# =============================================================================
# 2. اختبار تسجيل تعديل وحذف الصفقات في سجل التدقيق (Audit Logs)
# =============================================================================
@pytest.mark.asyncio
async def test_deal_update_and_delete_audit_logging(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """التحقق من توثيق تعديل بيانات الصفقة وحذفها الناعم في جدول audit_logs مع الفروقات."""
    contact = Contact(name="شركة التقنية المتقدمة", phone="+201199887766", stage=ContactStage.LEAD)
    db_session.add(contact)
    await db_session.flush()

    deal = Deal(
        title="صفقة برمجيات كبرى",
        value=Decimal("50000.00"),
        currency="SAR",
        stage=DealStage.LEAD,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # 1. تعديل الصفقة عبر مسار PATCH /pipeline/deals/{id}
    patch_resp = await auth_client.patch(
        f"/pipeline/deals/{deal.id}",
        data={
            "title": "صفقة برمجيات معدلة",
            "value": "75000",
            "stage": "proposal",
            "notes": "تم رفع القيمة بعد الاجتماع",
        },
    )
    assert patch_resp.status_code == 200

    # التحقق من تسجيل حدث DEAL_UPDATED في سجل التدقيق
    audit_update = await db_session.scalar(
        select(AuditLog)
        .where(
            AuditLog.entity_type == "deal",
            AuditLog.entity_id == deal.id,
            AuditLog.action == "DEAL_UPDATED",
        )
        .order_by(AuditLog.created_at.desc())
    )
    assert audit_update is not None
    assert audit_update.user_id == test_user.id
    assert audit_update.changes["before"]["value"] == 50000.0
    assert audit_update.changes["after"]["value"] == 75000.0

    # 2. حذف الصفقة عبر مسار DELETE /pipeline/deals/{id}
    del_resp = await auth_client.delete(f"/pipeline/deals/{deal.id}")
    assert del_resp.status_code == 200

    # التحقق من تسجيل حدث DEAL_DELETED في سجل التدقيق
    audit_delete = await db_session.scalar(
        select(AuditLog)
        .where(
            AuditLog.entity_type == "deal",
            AuditLog.entity_id == deal.id,
            AuditLog.action == "DEAL_DELETED",
        )
        .order_by(AuditLog.created_at.desc())
    )
    assert audit_delete is not None
    assert audit_delete.user_id == test_user.id
    assert audit_delete.changes["title"] == "صفقة برمجيات معدلة"
    assert audit_delete.changes["value"] == 75000.0


# =============================================================================
# 3. اختبار سياق الصفقات المفتوحة داخل نافذة تفاصيل التذكرة (بدون MissingGreenlet)
# =============================================================================
@pytest.mark.asyncio
async def test_ticket_detail_embeds_customer_active_deals(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """
    التحقق من أن جلب التذكرة يحمل صفقات العميل النشطة تلقائياً
    ويعرض قسم الصفقات وقيمتها في واجهة التذكرة دون أي خطأ async.
    """
    contact = Contact(
        name="مجموعة النور التجارية",
        phone="+966551234567",
        stage=ContactStage.WON,
    )
    db_session.add(contact)
    await db_session.flush()

    # إضافة صفقتين نشطتين للعميل
    deal1 = Deal(
        title="عقد استشارات سنوي",
        value=Decimal("120000.00"),
        currency="SAR",
        stage=DealStage.NEGOTIATION,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    deal2 = Deal(
        title="توسعة ترخيص خوادم",
        value=Decimal("45000.00"),
        currency="SAR",
        stage=DealStage.PROPOSAL,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add_all([deal1, deal2])
    await db_session.flush()

    ticket = Ticket(
        subject="مشكلة في تفعيل الخادم السحابي",
        description="العميل يواجه عطلاً في الخادم الجديد ويريد حلاً عاجلاً.",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add(ticket)
    await db_session.commit()

    # 1. التحقق من كفاءة التحميل المسبق في المستودع
    loaded_ticket = await ticket_repository.get_by_id(db_session, ticket.id)
    assert loaded_ticket is not None
    assert loaded_ticket.contact.active_deals_count == 2
    assert loaded_ticket.contact.total_deals_value == Decimal("165000.00")

    # 2. التحقق من عرض البيانات في استجابة المودال
    response = await auth_client.get(f"/tickets/{ticket.id}", headers={"HX-Request": "true"})
    assert response.status_code == 200
    html = response.text
    assert "الصفقات النشطة للعميل" in html
    assert "عقد استشارات سنوي" in html
    assert "165,000" in html


# =============================================================================
# 4. اختبار نافذة المتابعة السريعة وتحديث بطاقة الكانبان الموضعي (HTMX OOB Swap)
# =============================================================================
@pytest.mark.asyncio
async def test_kanban_quick_followup_modal_and_oob_swap(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """
    التحقق من تدفق المتابعة السريعة في الكانبان:
    1. جلب نافذة المتابعة GET /pipeline/deals/{id}/quick-followup
    2. إرسال الموعد والملاحظة POST
    3. التحقق من إرجاع البطاقة المحدثة بـ hx-swap-oob وتسجيل التدقيق
    """
    contact = Contact(name="شركة البناء الحديث", phone="+966509876543", stage=ContactStage.LEAD)
    db_session.add(contact)
    await db_session.flush()

    deal = Deal(
        title="مشروع التوريد الذكي",
        value=Decimal("80000.00"),
        currency="SAR",
        stage=DealStage.LEAD,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
        notes="ملاحظات أولية قديمة.",
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # 1. جلب المودال السريع
    get_resp = await auth_client.get(f"/pipeline/deals/{deal.id}/quick-followup")
    assert get_resp.status_code == 200
    assert "متابعة سريعة: مشروع التوريد الذكي" in get_resp.text
    assert 'name="next_action_at"' in get_resp.text

    # 2. إرسال المتابعة السريعة
    post_resp = await auth_client.post(
        f"/pipeline/deals/{deal.id}/quick-followup",
        data={
            "next_action_at": "2026-11-20T15:30",
            "notes": "تم الاتصال بالعميل وأبدى رغبة في عرض أسعار نهائي.",
        },
    )
    assert post_resp.status_code == 200
    post_html = post_resp.text

    # التأكد من احتواء الاستجابة على استبدال OOB لبطاقة الصفقة المحددة
    assert f'id="deal-card-{deal.id}"' in post_html
    assert 'hx-swap-oob="outerHTML"' in post_html
    assert "تم تحديث بطاقة الصفقة" in post_html

    # فحص قاعدة البيانات للتأكد من حفظ الموعد وإلحاق الملاحظة
    await db_session.refresh(deal)
    assert deal.next_action_at is not None
    assert deal.next_action_at.year == 2026
    assert deal.next_action_at.month == 11
    assert deal.next_action_at.day == 20
    assert "تم الاتصال بالعميل" in (deal.notes or "")

    # التحقق من تسجيل حدث DEAL_QUICK_FOLLOWUP في سجل التدقيق
    audit_qf = await db_session.scalar(
        select(AuditLog)
        .where(
            AuditLog.entity_type == "deal",
            AuditLog.entity_id == deal.id,
            AuditLog.action == "DEAL_QUICK_FOLLOWUP",
        )
        .order_by(AuditLog.created_at.desc())
    )
    assert audit_qf is not None
    assert audit_qf.user_id == test_user.id
    assert "next_action_at" in audit_qf.changes
