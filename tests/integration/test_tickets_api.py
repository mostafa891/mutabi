import json
import random

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.tickets.models import TicketPriority, TicketStatus
from nexuscrm.modules.tickets.repository import ticket_repository
from nexuscrm.modules.tickets.schemas import TicketCreate, TicketFilter
from nexuscrm.modules.tickets.service import ticket_service


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل كوكيز الجلسة لمستخدم الاختبار."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    """إنشاء عميل اختباري في قاعدة البيانات."""
    rnd = random.randint(100000, 999999)
    contact = Contact(
        name=f"عميل اختبار التذاكر {rnd}",
        phone=f"+966555{rnd}",
        email=f"ticket_contact_{rnd}@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        priority="high",
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


async def test_get_tickets_page_html(auth_client: AsyncClient):
    """التحقق من تحميل الصفحة الكاملة لقائمة التذاكر بنجاح مع كافة المكونات."""
    response = await auth_client.get("/tickets")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "تذاكر الدعم الفني" in response.text
    assert "tickets-table-container" in response.text
    assert "ticket-stats-cards" in response.text
    assert "btn-open-new-ticket" in response.text


async def test_get_tickets_htmx_partial(auth_client: AsyncClient):
    """التحقق من إرجاع جدول التذاكر الجزئي فقط عند إرسال ترويسة HX-Request."""
    response = await auth_client.get("/tickets", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "tickets-table-container" in response.text
    assert "<!DOCTYPE html>" not in response.text


async def test_get_new_ticket_modal(auth_client: AsyncClient, sample_contact: Contact):
    """التحقق من إرجاع نافذة فتح تذكرة جديدة مع تعبئة بيانات العميل الممرر."""
    response = await auth_client.get(
        f"/tickets/new?contact_id={sample_contact.id}",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "فتح تذكرة دعم فني جديدة" in response.text
    assert "ticket-create-form" in response.text
    assert sample_contact.name in response.text


async def test_create_ticket_htmx_success(
    auth_client: AsyncClient,
    sample_contact: Contact,
    test_user: User,
    db_session: AsyncSession,
):
    """اختبار إنشاء تذكرة عبر HTMX والتحقق من حساب مهلة SLA وإطلاق الأحداث."""
    form_data = {
        "contact_id": sample_contact.id,
        "subject": "عطل في معالجة طلب الدفع الإلكتروني",
        "description": "العميل يحاول الدفع عبر بطاقة مدى وتظهر رسالة خطأ 502",
        "priority": TicketPriority.URGENT.value,
        "assigned_to_user_id": test_user.id,
    }

    response = await auth_client.post(
        "/tickets",
        data=form_data,
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 201
    assert "tickets-table-container" in response.text
    assert "عطل في معالجة طلب الدفع الإلكتروني" in response.text
    assert sample_contact.name in response.text

    # التحقق من ترويسة HX-Trigger
    hx_trigger_raw = response.headers.get("HX-Trigger")
    assert hx_trigger_raw is not None
    trigger_data = json.loads(hx_trigger_raw)
    assert trigger_data.get("ticketSaved") is True
    assert "تم فتح تذكرة الدعم الفني بنجاح" in trigger_data.get("showToast", {}).get("message", "")

    # التحقق في قاعدة البيانات وحساب SLA
    tickets, count = await ticket_service.list_tickets(
        db_session,
        TicketFilter(search="عطل في معالجة طلب الدفع"),
    )
    assert count >= 1
    created_ticket = tickets[0]
    assert created_ticket.priority == TicketPriority.URGENT
    assert created_ticket.sla_deadline is not None
    # مهلة الـ URGENT هي 4 ساعات من الإنشاء
    diff_hours = (created_ticket.sla_deadline - created_ticket.created_at).total_seconds() / 3600
    assert abs(diff_hours - 4.0) < 0.1


async def test_create_ticket_short_subject_validation(
    auth_client: AsyncClient,
    sample_contact: Contact,
):
    """التحقق من رفض التذاكر ذات العناوين شديدة القصر."""
    response = await auth_client.post(
        "/tickets",
        data={
            "contact_id": sample_contact.id,
            "subject": "ab",
            "priority": "medium",
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400
    assert "موضوع التذكرة يجب أن يحتوي على 3 أحرف على الأقل" in response.text


async def test_update_ticket_status(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من التحديث السريع للحالة عبر Mini-Select وإرجاع السطر المحدث."""
    # إنشاء تذكرة أولاً
    ticket = await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="استفسار بخصوص تجديد الاشتراك السنوي",
            priority=TicketPriority.MEDIUM,
        ),
    )

    response = await auth_client.patch(
        f"/tickets/{ticket.id}/status",
        data={"status": TicketStatus.IN_PROGRESS.value},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    assert f"ticket-row-{ticket.id}" in response.text
    assert "قيد العمل" in response.text

    hx_trigger_raw = response.headers.get("HX-Trigger")
    assert hx_trigger_raw is not None
    trigger_data = json.loads(hx_trigger_raw)
    assert trigger_data.get("ticketUpdated") is True

    # التحقق من قاعدة البيانات
    refreshed = await ticket_repository.get_by_id(db_session, ticket.id)
    assert refreshed is not None
    assert refreshed.status == TicketStatus.IN_PROGRESS


async def test_filter_tickets_by_priority_and_status(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من دقة التصفية حسب الأولوية والحالة."""
    await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="أولوية عالية فريدة 999",
            priority=TicketPriority.HIGH,
        ),
    )
    await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="أولوية منخفضة فريدة 888",
            priority=TicketPriority.LOW,
        ),
    )

    # فلترة بالأولوية العالية فقط
    res_high = await auth_client.get(
        f"/tickets?priority={TicketPriority.HIGH.value}",
        headers={"HX-Request": "true"},
    )
    assert res_high.status_code == 200
    assert "أولوية عالية فريدة 999" in res_high.text
    assert "أولوية منخفضة فريدة 888" not in res_high.text


async def test_delete_ticket(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
    test_user: User,
):
    """التحقق من الحذف الناعم للتذكرة وتحديث الجدول."""
    ticket = await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة مخصصة للحذف",
            priority=TicketPriority.LOW,
            assigned_to_user_id=test_user.id,
        ),
    )

    response = await auth_client.delete(
        f"/tickets/{ticket.id}",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    hx_trigger = json.loads(response.headers.get("HX-Trigger", "{}"))
    assert hx_trigger.get("ticketDeleted") is True

    # التحقق من أن السجل غير متاح بالاستعلام الافتراضي
    not_found = await ticket_repository.get_by_id(db_session, ticket.id)
    assert not_found is None

    # والتحقق من أنه محفوظ ناعماً عند تمرير include_deleted=True
    deleted = await ticket_repository.get_by_id(db_session, ticket.id, include_deleted=True)
    assert deleted is not None
    assert deleted.is_deleted is True


async def test_get_ticket_kpis_endpoint(auth_client: AsyncClient):
    """التحقق من إرجاع بطاقات الـ KPIs العلوية المحدثة عبر HTMX."""
    response = await auth_client.get("/tickets/kpis", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "ticket-stats-cards" in response.text
    assert "التذاكر النشطة" in response.text
    assert "مفتوحة (جديدة)" in response.text
    assert "متأخرة عن الـ SLA" in response.text


async def test_contact_detail_displays_support_tickets(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من ظهور بطاقة التذاكر ومحتوياتها داخل صفحة العميل 360°."""
    await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة عميل خاصة للظهور في البروفايل",
            priority=TicketPriority.URGENT,
        ),
    )

    response = await auth_client.get(f"/contacts/{sample_contact.id}")
    assert response.status_code == 200
    assert "تذاكر الدعم الفني وخدمة العملاء" in response.text
    assert "تذكرة عميل خاصة للظهور في البروفايل" in response.text


async def test_tickets_pagination_controls(auth_client: AsyncClient):
    """التحقق من حساب الترقيم وظهور أزرار التنقل بين الصفحات واختيار الحجم."""
    response = await auth_client.get(
        "/tickets?limit=5&page=1",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "tickets-limit-select" in response.text
    assert "عرض " in response.text
    assert "من إجمالي" in response.text
    # إذا كان هناك أكثر من 5 تذاكر، تظهر أزرار التنقل
    if "tickets-next-page-btn" in response.text:
        res_p2 = await auth_client.get(
            "/tickets?limit=5&page=2",
            headers={"HX-Request": "true"},
        )
        assert res_p2.status_code == 200
        assert "tickets-prev-page-btn" in res_p2.text


async def test_tickets_export_csv_endpoint(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
    test_user: User,
):
    """التحقق من تصدير التذاكر إلى ملف CSV بترميز UTF-8 مع BOM لـ Excel ودقة الأعمدة."""
    test_user.role = UserRole.ADMIN
    await db_session.flush()

    # إنشاء تذكرة فريدة للتصدير
    await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة فريدة لاختبار التصدير 777",
            priority=TicketPriority.URGENT,
        ),
    )

    response = await auth_client.get("/tickets/export")
    assert response.status_code == 200
    assert "text/csv" in response.headers.get("content-type", "")
    assert "attachment; filename=" in response.headers.get("content-disposition", "")
    # فحص UTF-8 BOM في بداية الملف
    assert response.content.startswith(b"\xef\xbb\xbf")
    assert "رقم التذكرة,الموضوع,الوصف,اسم العميل" in response.text
    assert "تذكرة فريدة لاختبار التصدير 777" in response.text


async def test_closed_ticket_sla_status_distinct_from_resolved(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من أن التذكرة المغلقة لا تظهر كـ 'تم الحل بنجاح' بل تظهر بوضوح كـ 'مغلقة نهائياً'."""
    # 1. إنشاء تذكرة وتعيينها كـ مغلقة (CLOSED)
    closed_ticket = await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة مغلقة نهائياً 101",
            priority=TicketPriority.MEDIUM,
        ),
    )
    await ticket_service.update_status(db_session, closed_ticket.id, TicketStatus.CLOSED)

    # 2. إنشاء تذكرة وتعيينها كـ تم حلها (RESOLVED)
    resolved_ticket = await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة محلولة بنجاح 202",
            priority=TicketPriority.MEDIUM,
        ),
    )
    await ticket_service.update_status(db_session, resolved_ticket.id, TicketStatus.RESOLVED)

    # 3. فحص get_sla_status منطقياً
    sla_closed = ticket_service.get_sla_status(closed_ticket)
    assert sla_closed["text"] == "مغلقة نهائياً"
    assert sla_closed["label"] == "مغلقة"
    assert sla_closed["is_overdue"] is False

    sla_resolved = ticket_service.get_sla_status(resolved_ticket)
    assert sla_resolved["text"] == "تم الحل بنجاح"
    assert sla_resolved["label"] == "تم الحل"
    assert sla_resolved["is_overdue"] is False

    # 4. فحص استجابة الواجهة عند جلب سطر التذكرة المغلقة عبر HTMX
    response = await auth_client.get("/tickets?search=101", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "مغلقة نهائياً" in response.text
    assert "تذكرة مغلقة نهائياً 101" in response.text


async def test_ticket_soft_delete_restore_and_purge(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
    test_user: User,
):
    """التحقق من دورة حياة سلة المحذوفات للتذاكر: الحذف الناعم، الاسترجاع، والحذف النهائي بصلاحية الجذر."""
    test_user.role = UserRole.ROOT
    await db_session.flush()
    # 1. إنشاء تذكرة
    ticket = await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة لاختبار سلة المحذوفات 999",
            priority=TicketPriority.LOW,
        ),
    )

    # 2. الحذف الناعم DELETE /tickets/{id}
    del_resp = await auth_client.delete(f"/tickets/{ticket.id}", headers={"HX-Request": "true"})
    assert del_resp.status_code == 200
    assert "ticketDeleted" in del_resp.headers.get("HX-Trigger", "")

    # 3. التأكد من أنها لا تظهر في القائمة النشطة
    active_resp = await auth_client.get(
        "/tickets?search=999&view_deleted=false", headers={"HX-Request": "true"}
    )
    assert active_resp.status_code == 200
    assert "تذكرة لاختبار سلة المحذوفات 999" not in active_resp.text

    # 4. التأكد من ظهورها في سلة المحذوفات
    trash_resp = await auth_client.get(
        "/tickets?search=999&view_deleted=true", headers={"HX-Request": "true"}
    )
    assert trash_resp.status_code == 200
    assert "تذكرة لاختبار سلة المحذوفات 999" in trash_resp.text
    assert "استرجاع" in trash_resp.text
    assert "حذف نهائي" in trash_resp.text

    # 5. استرجاع التذكرة POST /tickets/{id}/restore
    restore_resp = await auth_client.post(
        f"/tickets/{ticket.id}/restore", headers={"HX-Request": "true"}
    )
    assert restore_resp.status_code == 200
    assert "ticketRestored" in restore_resp.headers.get("HX-Trigger", "")

    # 6. التأكد من عودتها للقائمة النشطة
    active_again = await auth_client.get(
        "/tickets?search=999&view_deleted=false", headers={"HX-Request": "true"}
    )
    assert active_again.status_code == 200
    assert "تذكرة لاختبار سلة المحذوفات 999" in active_again.text

    # 7. حذف ناعم مجدداً ثم حذف نهائي DELETE /tickets/{id}/purge
    await auth_client.delete(f"/tickets/{ticket.id}", headers={"HX-Request": "true"})
    purge_resp = await auth_client.delete(
        f"/tickets/{ticket.id}/purge", headers={"HX-Request": "true"}
    )
    assert purge_resp.status_code == 200
    assert "ticketPurged" in purge_resp.headers.get("HX-Trigger", "")

    # 8. التأكد من زوالها التام حتى من سلة المحذوفات
    trash_again = await auth_client.get(
        "/tickets?search=999&view_deleted=true", headers={"HX-Request": "true"}
    )
    assert trash_again.status_code == 200
    assert "تذكرة لاختبار سلة المحذوفات 999" not in trash_again.text


async def test_get_ticket_details_modal_htmx(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من جلب تفاصيل التذكرة والمخطط الزمني للـ SLA عبر HTMX."""
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="استفسار عن الفاتورة الضريبية الشهرية",
            description="العميل يرغب في استخراج الفاتورة الضريبية لشهري يناير وفبراير",
            priority=TicketPriority.MEDIUM,
        ),
    )

    response = await auth_client.get(f"/tickets/{ticket.id}", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "استفسار عن الفاتورة الضريبية الشهرية" in response.text
    assert sample_contact.name in response.text
    assert "المخطط الزمني لاتفاقية مستوى الخدمة" in response.text
    assert "سجل المحادثة والملاحظات الداخلية" in response.text


async def test_get_ticket_details_json(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من جلب تفاصيل التذكرة كـ JSON مطابق لمخطط TicketResponse."""
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تحديث عنوان التوصيل للطلب #4501",
            priority=TicketPriority.LOW,
        ),
    )

    response = await auth_client.get(f"/tickets/{ticket.id}")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == ticket.id
    assert data["subject"] == "تحديث عنوان التوصيل للطلب #4501"
    assert data["contact_id"] == sample_contact.id
    assert data["contact_name"] == sample_contact.name
    assert "comments" in data
    assert isinstance(data["comments"], list)


async def test_add_public_comment_and_first_response_tracking(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من إضافة رد للعميل، تسجيل أول استجابة، والانتقال التلقائي إلى IN_PROGRESS."""
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="مشكلة في إعادة تعيين كلمة المرور",
            priority=TicketPriority.HIGH,
        ),
    )
    assert ticket.first_responded_at is None
    assert ticket.status == TicketStatus.OPEN

    ticket_id = ticket.id
    comment_data = {
        "content": "تم إرسال رابط إعادة التعيين الجديد إلى بريدك المسجل لدينا.",
        "is_internal": "false",
    }
    response = await auth_client.post(
        f"/tickets/{ticket_id}/comments",
        data=comment_data,
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 201
    assert "تم إرسال رابط إعادة التعيين الجديد" in response.text
    assert "رد للعميل" in response.text
    assert "commentAdded" in response.headers.get("HX-Trigger", "")

    # فحص التذكرة بعد الرد
    db_session.expire_all()
    updated_ticket = await ticket_repository.get_by_id(db_session, ticket_id)
    assert updated_ticket is not None
    assert updated_ticket.first_responded_at is not None
    assert updated_ticket.status == TicketStatus.IN_PROGRESS
    assert len(updated_ticket.comments) == 1
    assert updated_ticket.comments[0].is_internal is False


async def test_add_internal_note(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من إضافة ملاحظة داخلية سرية للموظفين."""
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="طلب ترقية اشتراك الشركة للباقة الاحترافية",
            priority=TicketPriority.MEDIUM,
        ),
    )
    ticket_id = ticket.id

    comment_data = {
        "content": "تم التواصل مع المدير المالي للموافقة على الخصم الخاص بنسبة 15%.",
        "is_internal": "true",
    }
    response = await auth_client.post(
        f"/tickets/{ticket_id}/comments",
        data=comment_data,
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 201
    assert "ملاحظة داخلية" in response.text
    assert "تم التواصل مع المدير المالي" in response.text

    db_session.expire_all()
    updated_ticket = await ticket_repository.get_by_id(db_session, ticket_id)
    assert updated_ticket is not None
    assert len(updated_ticket.comments) == 1
    assert updated_ticket.comments[0].is_internal is True


async def test_ticket_resolution_and_sla_breach_calculation(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من حساب وقت الحل وتحديد خرق الـ SLA عند تجاوز المهلة."""
    from datetime import UTC, datetime, timedelta

    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة لاختبار خرق مهلة الـ SLA والحل",
            priority=TicketPriority.URGENT,
        ),
    )
    # تعيين مهلة منتهية في الماضي لاختبار كشف خرق الـ SLA
    ticket.sla_deadline = datetime.now(UTC) - timedelta(hours=2)
    await db_session.commit()
    await db_session.refresh(ticket)

    # تغيير الحالة إلى RESOLVED
    res = await auth_client.patch(
        f"/tickets/{ticket.id}/status",
        data={"status": TicketStatus.RESOLVED.value},
        headers={"HX-Request": "true"},
    )
    assert res.status_code == 200

    updated_ticket = await ticket_repository.get_by_id(db_session, ticket.id)
    assert updated_ticket is not None
    assert updated_ticket.status == TicketStatus.RESOLVED
    assert updated_ticket.resolved_at is not None
    assert updated_ticket.is_sla_breached is True


async def test_sla_automatic_escalation_and_system_note(
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من الرصد الآلي للتذاكر المتأخرة وتصعيد أولوياتها وتدوين ملاحظة نظام داخلية."""
    from datetime import UTC, datetime, timedelta

    past_time = datetime.now(UTC) - timedelta(hours=3)

    # 1. إنشاء تذكرة بأولوية LOW متأخرة
    ticket_low = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة منخفضة متأخرة للتصعيد",
            priority=TicketPriority.LOW,
        ),
    )
    ticket_low.sla_deadline = past_time

    # 2. إنشاء تذكرة بأولوية MEDIUM متأخرة
    ticket_med = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة متوسطة متأخرة للتصعيد",
            priority=TicketPriority.MEDIUM,
        ),
    )
    ticket_med.sla_deadline = past_time

    # 3. إنشاء تذكرة بأولوية HIGH متأخرة
    ticket_high = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة عالية متأخرة للتصعيد",
            priority=TicketPriority.HIGH,
        ),
    )
    ticket_high.sla_deadline = past_time

    await db_session.commit()

    low_id, med_id, high_id = ticket_low.id, ticket_med.id, ticket_high.id

    # تشغيل محرك الفحص والتصعيد
    result = await ticket_service.check_and_escalate_sla_breaches(db_session)
    assert result["breached_count"] >= 3
    assert low_id in result["escalated_ticket_ids"]
    assert med_id in result["escalated_ticket_ids"]
    assert high_id in result["escalated_ticket_ids"]

    # فحص التذكرة المنخفضة -> تم تصعيدها لـ MEDIUM
    db_session.expire_all()
    t_low = await ticket_repository.get_by_id(db_session, low_id)
    assert t_low is not None
    assert t_low.is_sla_breached is True
    assert t_low.priority == TicketPriority.MEDIUM
    assert any("SLA Breach Escalation" in c.content for c in t_low.comments)

    # فحص التذكرة المتوسطة -> تم تصعيدها لـ HIGH
    t_med = await ticket_repository.get_by_id(db_session, med_id)
    assert t_med is not None
    assert t_med.is_sla_breached is True
    assert t_med.priority == TicketPriority.HIGH

    # فحص التذكرة العالية -> تم تصعيدها لـ URGENT
    t_high = await ticket_repository.get_by_id(db_session, high_id)
    assert t_high is not None
    assert t_high.is_sla_breached is True
    assert t_high.priority == TicketPriority.URGENT


async def test_arq_check_sla_deadlines_task(
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من عمل مهمة الخلفية الدورية check_sla_deadlines_task بنجاح."""
    from datetime import UTC, datetime, timedelta

    from nexuscrm.workers.tasks import check_sla_deadlines_task

    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة لاختبار الـ ARQ Worker Cron",
            priority=TicketPriority.MEDIUM,
        ),
    )
    ticket.sla_deadline = datetime.now(UTC) - timedelta(minutes=15)
    await db_session.commit()
    ticket_id = ticket.id

    # استدعاء دالة المهمة بمحاكاة سياق ARQ Worker
    ctx = {
        "session_factory": lambda: db_session,
    }
    result = await check_sla_deadlines_task(ctx)
    assert "breached_count" in result
    assert result["breached_count"] >= 1
    assert ticket_id in result["escalated_ticket_ids"]

    db_session.expire_all()
    updated = await ticket_repository.get_by_id(db_session, ticket_id)
    assert updated is not None
    assert updated.is_sla_breached is True
    assert updated.priority == TicketPriority.HIGH


async def test_tickets_bulk_status_and_delete(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
    test_user: User,
):
    """التحقق من تحديث حالة تذاكر متعددة وحذفها جماعياً ونقلها لسلة المحذوفات."""
    # 1. إنشاء تذكرتين
    t1 = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة مجمعة 1",
            priority=TicketPriority.LOW,
            assigned_to_user_id=test_user.id,
        ),
    )
    t2 = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة مجمعة 2",
            priority=TicketPriority.MEDIUM,
            assigned_to_user_id=test_user.id,
        ),
    )

    t1_id = t1.id
    t2_id = t2.id

    # 2. تحديث الحالة الجماعي إلى RESOLVED
    bulk_status_resp = await auth_client.post(
        "/tickets/bulk/status",
        data={"ticket_ids": f"{t1_id},{t2_id}", "status": "resolved"},
        headers={"HX-Request": "true"},
    )
    assert bulk_status_resp.status_code == 200
    assert "ticketSaved" in bulk_status_resp.headers.get("HX-Trigger", "")

    # التأكد من تحديث الحالة
    db_session.expire_all()
    updated_t1 = await ticket_repository.get_by_id(db_session, t1_id)
    assert updated_t1.status == TicketStatus.RESOLVED

    # 3. الحذف الجماعي الناعم
    bulk_del_resp = await auth_client.post(
        "/tickets/bulk/delete",
        data={"ticket_ids": f"{t1_id},{t2_id}"},
        headers={"HX-Request": "true"},
    )
    assert bulk_del_resp.status_code == 200
    assert "ticketDeleted" in bulk_del_resp.headers.get("HX-Trigger", "")

    # التأكد من اختفائهما من الجدول النشط وظهورهما في سلة المحذوفات
    active_resp = await auth_client.get(
        "/tickets?view_deleted=false", headers={"HX-Request": "true"}
    )
    assert active_resp.status_code == 200
    assert "تذكرة مجمعة 1" not in active_resp.text

    trash_resp = await auth_client.get(
        "/tickets?search=مجمعة&view_deleted=true", headers={"HX-Request": "true"}
    )
    assert trash_resp.status_code == 200
    assert "تذكرة مجمعة 1" in trash_resp.text


async def test_ticket_direct_browser_navigation_redirects_away_from_raw_json(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من أن متصفحات الويب الحقيقية لا تستلم JSON خام عند طلب /tickets/{id} بل يُعاد توجيهها."""
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="فحص التنقل المباشر للمتصفح",
            priority=TicketPriority.MEDIUM,
        ),
    )

    # محاكاة طلب المتصفح البشري العادي (Accept: text/html)
    browser_resp = await auth_client.get(
        f"/tickets/{ticket.id}",
        headers={"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
        follow_redirects=False,
    )
    assert browser_resp.status_code == 303
    assert "/tickets?search=" in browser_resp.headers["location"]


async def test_guided_play_mode_skip_releases_ticket_and_advances(
    auth_client: AsyncClient,
    sample_contact: Contact,
    test_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من القاعدتين 10 و12 في الوضع الموجه (Guided Play Mode):
    1. نافذة مبرر التخطي توجه استجابة HTMX إلى #ticket-modal-body الفعلي وتغلق نافذة التخطي.
    2. عند تخطي التذكرة المسحوبة بمبرر إلزامي، يتم تحرير التذكرة المتخطاة وإعادتها للطابور العام (OPEN / غير مسندة)
       مع توثيق سبب التخطي كملاحظة داخلية، وسحب التذكرة التالية المختلفة فوراً للموظف.
    """
    t1 = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة طارئة أولى للتخطي في الوضع الموجه",
            priority=TicketPriority.URGENT,
        ),
    )
    t2 = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة عالية ثانية للسحب التلقائي بعد التخطي",
            priority=TicketPriority.HIGH,
        ),
    )
    # إبقاء التذكرتين في طابور الانتظار غير المسند قبل بدء الوضع الموجه
    t1.assigned_to_user_id = None
    t2.assigned_to_user_id = None
    await db_session.commit()

    t1_id = t1.id
    t2_id = t2.id

    # 1. فحص عقد واجهة نافذة التخطي (DOM Target Contract)
    modal_resp = await auth_client.get(
        f"/tickets/{t1_id}/skip-modal",
        headers={"HX-Request": "true"},
    )
    assert modal_resp.status_code == 200
    assert 'hx-target="#ticket-modal-body"' in modal_resp.text
    assert 'hx-target="#ticket-detail-modal"' not in modal_resp.text

    # 2. سحب التذكرة الأولى عبر الوضع الموجه (Play Next)
    play_resp = await auth_client.post(
        "/tickets/play-next",
        headers={"HX-Request": "true"},
    )
    assert play_resp.status_code == 200
    assert "تذكرة طارئة أولى للتخطي في الوضع الموجه" in play_resp.text

    # 3. تخطي التذكرة الأولى بمبرر إلزامي وسحب التذكرة الثانية
    skip_resp = await auth_client.post(
        f"/tickets/{t1_id}/skip-guided",
        data={
            "reason": "خارج نطاق التخصص الفني",
            "skip_notes": "تتطلب مهندس شبكات مختص",
        },
        headers={"HX-Request": "true"},
    )
    assert skip_resp.status_code == 200
    assert "تذكرة عالية ثانية للسحب التلقائي بعد التخطي" in skip_resp.text

    # 4. التحقق من حالة قاعدة البيانات للتذكرة المتخطاة والتذكرة التالية
    db_session.expire_all()
    skipped_t1 = await ticket_repository.get_by_id(db_session, t1_id)
    claimed_t2 = await ticket_repository.get_by_id(db_session, t2_id)

    assert skipped_t1 is not None
    assert skipped_t1.assigned_to_user_id is None
    assert skipped_t1.status == TicketStatus.OPEN
    assert any(c.is_internal and "خارج نطاق التخصص الفني" in c.content for c in skipped_t1.comments)

    assert claimed_t2 is not None
    assert claimed_t2.assigned_to_user_id == test_user.id
    assert claimed_t2.status == TicketStatus.IN_PROGRESS
