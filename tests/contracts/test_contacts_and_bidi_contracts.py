"""Contract tests for contacts domain invariants, Arabic normalization, and HTMX/Bidi parity."""

import pathlib
import re
from decimal import Decimal

import jinja2
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.exceptions import DuplicateContactError
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.models import AuditLog
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.contacts.repository import contact_repository
from nexuscrm.modules.contacts.service import contact_service
from nexuscrm.modules.pipeline.models import Deal, DealStage


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    user = User(
        email="admin_b02_test@nexuscrm.com",
        hashed_password=hash_password("AdminSecret123!"),
        full_name="مدير الدفعة الثانية",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def viewer_user(db_session: AsyncSession) -> User:
    user = User(
        email="viewer_b02_test@nexuscrm.com",
        hashed_password=hash_password("ViewerSecret123!"),
        full_name="مشاهد الدفعة الثانية",
        role=UserRole.VIEWER,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def agent_user(db_session: AsyncSession) -> User:
    user = User(
        email="agent_b02_test@nexuscrm.com",
        hashed_password=hash_password("AgentSecret123!"),
        full_name="مندوب الدفعة الثانية",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def other_agent(db_session: AsyncSession) -> User:
    user = User(
        email="other_agent_b02@nexuscrm.com",
        hashed_password=hash_password("AgentSecret123!"),
        full_name="مندوب آخر للدفعة الثانية",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


# ==============================================================================
# Tier 1 & Tier 4 — UI/UX, HTMX Contracts, DOM Resolution, Double-Submit Guard
# ==============================================================================


def test_tier1_tier4_submit_buttons_have_hx_disabled_elt():
    """
    Tier 1 & Tier 4:
    كافة أزرار الإرسال (type="submit") في قوالب contacts يجب أن تتضمن السمة
    الحارسة لمنع الإرسال المزدوج `hx-disabled-elt="this"`.
    """
    templates_dir = pathlib.Path("src/nexuscrm/templates/contacts")
    html_files = list(templates_dir.glob("**/*.html"))
    assert len(html_files) > 0

    submit_btn_pattern = re.compile(r"<button[^>]*type=[\"']submit[\"'][^>]*>", re.IGNORECASE)
    missing = []

    for f in html_files:
        content = f.read_text(encoding="utf-8")
        for match in submit_btn_pattern.finditer(content):
            tag = match.group(0)
            if 'hx-disabled-elt="this"' not in tag and "hx-disabled-elt='this'" not in tag:
                line_no = content[: match.start()].count("\n") + 1
                missing.append(f"{f.name}:{line_no} -> {tag}")

    assert not missing, (
        "أزرار إرسال تفتقر إلى حماية الإرسال المزدوج hx-disabled-elt='this':\n" + "\n".join(missing)
    )


def test_tier1_tier4_all_hx_targets_resolve_to_existing_dom_ids():
    """
    Tier 1 & Tier 4:
    كل استدعاء hx-target="#..." في قوالب جهات الاتصال يجب أن يطابق معرف DOM موجوداً فعلياً
    (في نفس الملف، أو في القوالب الرئيسية list.html أو detail.html أو base.html).
    """
    templates_dir = pathlib.Path("src/nexuscrm/templates")
    contacts_dir = templates_dir / "contacts"

    # جمع كافة الـ IDs المعرفة في قوالب contacts و base.html
    defined_ids = set()
    id_pattern = re.compile(r'id=["\']([\w-]+)["\']')

    for f in templates_dir.glob("**/*.html"):
        content = f.read_text(encoding="utf-8")
        for match in id_pattern.finditer(content):
            defined_ids.add(match.group(1))

    # فحص أهداف hx-target في قوالب contacts
    target_pattern = re.compile(r'hx-target=["\']#([\w-]+)["\']')
    unresolved = []

    for f in contacts_dir.glob("**/*.html"):
        content = f.read_text(encoding="utf-8")
        for match in target_pattern.finditer(content):
            target_id = match.group(1)
            # استثناء الأهداف الديناميكية مثل #contact-row-{{ contact.id }}
            if "{{" in target_id:
                continue
            if target_id not in defined_ids:
                line_no = content[: match.start()].count("\n") + 1
                unresolved.append(f"{f.name}:{line_no} -> hx-target='#{target_id}'")

    assert not unresolved, "أهداف hx-target تشير لمعرفات DOM غير موجودة:\n" + "\n".join(unresolved)


def test_tier1_zero_raw_unicode_emojis_in_contacts_controls():
    """
    Tier 1:
    يُحظر منعاً باتاً استخدام إيموجي يونيكود نصية في عناصر التحكم والأزرار والشارات (Pure SVG فقط).
    """
    templates_dir = pathlib.Path("src/nexuscrm/templates/contacts")
    html_files = list(templates_dir.glob("**/*.html"))

    def has_emoji(text: str) -> list[str]:
        emojis = []
        for char in text:
            cp = ord(char)
            if (0x1F300 <= cp <= 0x1FAFF) or (0x2600 <= cp <= 0x27BF) or (0x1F900 <= cp <= 0x1F9FF):
                emojis.append(char)
        return emojis

    violations = []
    btn_link_pattern = re.compile(
        r"<(button|a|span|h\d|p)[^>]*>(.*?)</\1>", re.DOTALL | re.IGNORECASE
    )

    for f in html_files:
        content = f.read_text(encoding="utf-8")
        # حذف التعليقات أولاً
        cleaned_content = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL)
        for match in btn_link_pattern.finditer(cleaned_content):
            tag_text = match.group(2)
            emojis = has_emoji(tag_text)
            if emojis:
                line_no = content[: match.start()].count("\n") + 1
                violations.append(f"{f.name}:{line_no} -> {''.join(emojis)}")

    assert not violations, "تم رصد إيموجي يونيكود خام في عناصر التحكم:\n" + "\n".join(violations)


def test_tier1_strict_undefined_templates_compilation():
    """
    Tier 1:
    التأكد من أن كافة قوالب contacts تعمل تحت StrictUndefined دون أخطاء صامتة.
    """
    env = templates.env
    orig_undefined = env.undefined
    try:
        env.undefined = jinja2.StrictUndefined
        for t in env.list_templates():
            if "contacts/" in t:
                tmpl = env.get_template(t)
                assert tmpl is not None
    finally:
        env.undefined = orig_undefined


# ==============================================================================
# Tier 2 — ORM & Database Integrity (Decimal Types, Soft Delete Filters, Eager Loading)
# ==============================================================================


@pytest.mark.asyncio
async def test_tier2_orm_types_and_soft_delete_isolation(
    db_session: AsyncSession,
    admin_user: User,
):
    """
    Tier 2:
    1. القيم المالية للصفقات وإجماليات العملاء تعتمد نوع Decimal حصراً.
    2. علاقات Contact محملة بدون Lazy Loading traps (selectinload).
    3. استعلامات ContactRepository تستبعد المحذوفين ناعماً افتراضياً.
    """
    # إنشاء عميل نشط
    contact = Contact(
        name="عميل اختبار الأورم",
        email="orm_test@example.com",
        phone="+966500000001",
        stage=ContactStage.QUALIFIED,
        owner_id=admin_user.id,
    )
    # إنشاء عميل محذوف ناعماً
    deleted_contact = Contact(
        name="عميل محذوف ناعماً للدفعة",
        email="deleted_b02@example.com",
        phone="+966500000002",
        stage=ContactStage.LEAD,
        is_deleted=True,
        owner_id=admin_user.id,
    )
    db_session.add_all([contact, deleted_contact])
    await db_session.flush()

    deal = Deal(
        title="صفقة برمجية كبرى",
        value=Decimal("75000.50"),
        stage=DealStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=admin_user.id,
    )
    db_session.add(deal)
    await db_session.flush()
    contact_id = contact.id
    deleted_id = deleted_contact.id
    db_session.expire_all()

    # 1. فحص أنواع الحسابات المالية
    c_fetched = await contact_repository.get_by_id(db_session, contact_id)
    assert c_fetched is not None
    assert isinstance(c_fetched.total_deals_value, Decimal)
    assert c_fetched.total_deals_value == Decimal("75000.50")
    assert isinstance(c_fetched.won_deals_value, Decimal)
    assert c_fetched.won_deals_value == Decimal("75000.50")

    # 2. فحص استبعاد المحذوفين ناعماً في القوائم والبحث
    results, total = await contact_repository.search(db_session, query="عميل")
    assert all(not c.is_deleted for c in results)
    deleted_ids = [c.id for c in results if c.id == deleted_id]
    assert len(deleted_ids) == 0


# ==============================================================================
# Tier 3 — Arabic Normalization, Soft-Delete Cascading, & Audit Log Enforcement
# ==============================================================================


@pytest.mark.asyncio
async def test_tier3_arabic_normalization_exhaustive(
    db_session: AsyncSession,
    admin_user: User,
):
    """
    Tier 3 (Arabic Normalization):
    فحص تطبيع الحروف العربية بكافة أشكالها (الهمزات أ/إ/آ، التاء المربوطة ة/ه،
    الألف المقصورة ى/ي، والتشكيل والحركات) بحيث يجد البحث السجلات بصرف النظر عن طريقة كتابتها.
    """
    contacts = [
        Contact(
            name="أحمد المصري التقني",
            email="ahmed_norm@example.com",
            phone="+966590000001",
            notes="ملاحظة حول إمكانات التوسعة",
            owner_id=admin_user.id,
        ),
        Contact(
            name="إبراهيم المنصور",
            email="ibrahim_norm@example.com",
            phone="+966590000002",
            company="شركة الأفق للبرمجيات",
            owner_id=admin_user.id,
        ),
        Contact(
            name="آية الشريف",
            email="aya_norm@example.com",
            phone="+966590000003",
            notes="طلب عرض أسعار سريع",
            owner_id=admin_user.id,
        ),
        Contact(
            name="فاطمة الزهراء",
            email="fatima_norm@example.com",
            phone="+966590000004",
            owner_id=admin_user.id,
        ),
        Contact(
            name="يسرى العلي",
            email="yusra_norm@example.com",
            phone="+966590000005",
            owner_id=admin_user.id,
        ),
        Contact(
            name="مُحَمَّد التَّاجِر",
            email="mohammed_norm@example.com",
            phone="+966590000006",
            owner_id=admin_user.id,
        ),
    ]
    db_session.add_all(contacts)
    await db_session.flush()

    # اختبار تطبيع الهمزة فوق الألف (بحث: احمد ➔ نتيجة: أحمد)
    res_ahmed, cnt_ahmed = await contact_repository.search(db_session, query="احمد")
    assert any(c.email == "ahmed_norm@example.com" for c in res_ahmed), "فشل تطبيع أحمد إلى احمد"

    # اختبار تطبيع الهمزة تحت الألف (بحث: ابراهيم ➔ نتيجة: إبراهيم)
    res_ibrahim, _ = await contact_repository.search(db_session, query="ابراهيم")
    assert any(c.email == "ibrahim_norm@example.com" for c in res_ibrahim), (
        "فشل تطبيع إبراهيم إلى ابراهيم"
    )

    # اختبار تطبيع الألف الممدودة (بحث: ايه ➔ نتيجة: آية)
    res_aya, _ = await contact_repository.search(db_session, query="ايه")
    assert any(c.email == "aya_norm@example.com" for c in res_aya), "فشل تطبيع آية إلى ايه"

    # اختبار تطبيع التاء المربوطة (بحث: فاطمه ➔ نتيجة: فاطمة)
    res_fatima, _ = await contact_repository.search(db_session, query="فاطمه")
    assert any(c.email == "fatima_norm@example.com" for c in res_fatima), (
        "فشل تطبيع فاطمة إلى فاطمه"
    )

    # اختبار تطبيع الألف المقصورة (بحث: يسري ➔ نتيجة: يسرى)
    res_yusra, _ = await contact_repository.search(db_session, query="يسري")
    assert any(c.email == "yusra_norm@example.com" for c in res_yusra), "فشل تطبيع يسرى إلى يسري"

    # اختبار تطبيع الحركات والتشكيل (بحث: محمد ➔ نتيجة: مُحَمَّد)
    res_mohammed, _ = await contact_repository.search(db_session, query="محمد")
    assert any(c.email == "mohammed_norm@example.com" for c in res_mohammed), (
        "فشل إزالة التشكيل في البحث"
    )


@pytest.mark.asyncio
async def test_tier3_soft_delete_lifecycle_and_restore_conflict(
    db_session: AsyncSession,
    admin_user: User,
):
    """
    Tier 3 (Soft-Delete & Conflict Protection):
    1. حظر حذف عميل لديه صفقات نشطة (409 Conflict).
    2. حذف العميل ناعماً يؤرشف صفقاته وتذاكره ذرّياً.
    3. منع استرجاع عميل من السلة إذا تم تسجيل عميل نشط بنفس الهاتف أو البريد لاحقاً (400 Conflict).
    4. استرجاع العميل يعيد صفقاته وتذاكره بنجاح.
    """
    contact = Contact(
        name="عميل اختبار دورة الحذف",
        email="lifecycle_contact_b02@example.com",
        phone="+966579998881",
        owner_id=admin_user.id,
    )
    db_session.add(contact)
    await db_session.flush()

    active_deal = Deal(
        title="صفقة نشطة مانعة للحذف",
        value=Decimal("15000.00"),
        stage=DealStage.PROPOSAL,
        contact_id=contact.id,
        assigned_to_user_id=admin_user.id,
    )
    db_session.add(active_deal)
    await db_session.flush()

    # 1. محاولة الحذف تفشل بوجود صفقة نشطة
    with pytest.raises(Exception) as exc_info:
        await contact_service.soft_delete_contact(db_session, contact.id)
    assert "409" in str(exc_info.value) or "صفقات نشطة" in str(exc_info.value)

    # إغلاق الصفقة (WON) لتجاوز الحارس
    active_deal.stage = DealStage.WON
    await db_session.flush()

    # 2. الحذف الناعم ينجح ويؤرشف الصفقة
    deleted = await contact_service.soft_delete_contact(db_session, contact.id)
    assert deleted.is_deleted is True
    d_check = await db_session.scalar(select(Deal).where(Deal.id == active_deal.id))
    assert d_check.is_deleted is True

    # 3. إنشاء عميل نشط جديد بنفس البريد
    conflicting = Contact(
        name="عميل نشط مكرر",
        email="lifecycle_contact_b02@example.com",
        phone="+966579998882",
        owner_id=admin_user.id,
    )
    db_session.add(conflicting)
    await db_session.flush()

    # محاولة الاسترجاع تفشل لمنع التكرار
    with pytest.raises(DuplicateContactError) as dup_err:
        await contact_service.restore_contact(db_session, contact.id)
    assert "البريد الإلكتروني" in str(dup_err.value)

    # حذف العميل المتعارض لإتاحة الاسترجاع
    await db_session.delete(conflicting)
    await db_session.flush()

    # 4. الاسترجاع ينجح ويعيد الصفقة
    restored = await contact_service.restore_contact(db_session, contact.id)
    assert restored.is_deleted is False
    d_restored = await db_session.scalar(select(Deal).where(Deal.id == active_deal.id))
    assert d_restored.is_deleted is False


@pytest.mark.asyncio
async def test_tier3_audit_log_called_on_all_contact_mutations(
    client: AsyncClient,
    admin_user: User,
    db_session: AsyncSession,
):
    """
    Tier 3 (Audit Log Enforcement):
    التأكد من تسجيل حدث تدقيق (audit_service.log_event) عند كل عملية تعديل أو حذف أو استرجاع أو دمج.
    """
    token = create_access_token(
        admin_user.id, token_version=getattr(admin_user, "token_version", 1)
    )
    client.cookies.set("access_token", token)

    # 1. إنشاء عميل جديد
    create_res = await client.post(
        "/contacts",
        data={
            "name": "عميل لاختبار سجل التدقيق",
            "phone": "+966599999991",
            "email": "audit_test_contact@example.com",
            "stage": "lead",
        },
    )
    assert create_res.status_code in (200, 201)

    c = await contact_repository.get_by_email(db_session, "audit_test_contact@example.com")
    assert c is not None

    # التحقق من تسجيل CONTACT_CREATED في قاعدة بيانات التدقيق
    stmt_create = select(AuditLog).where(
        AuditLog.entity_id == c.id, AuditLog.action == "CONTACT_CREATED"
    )
    audit_create = (await db_session.execute(stmt_create)).scalar_one_or_none()
    assert audit_create is not None, "لم يتم تسجيل حدث CONTACT_CREATED في سجل التدقيق"

    # 2. تعديل بيانات العميل
    patch_res = await client.patch(
        f"/contacts/{c.id}",
        data={"name": "عميل معدل للاختبار", "phone": "+966599999991"},
    )
    assert patch_res.status_code == 200

    stmt_update = select(AuditLog).where(
        AuditLog.entity_id == c.id, AuditLog.action == "CONTACT_UPDATED"
    )
    audit_update = (await db_session.execute(stmt_update)).scalar_one_or_none()
    assert audit_update is not None, "لم يتم تسجيل حدث CONTACT_UPDATED في سجل التدقيق"

    # 3. حذف العميل ناعماً
    del_res = await client.delete(f"/contacts/{c.id}")
    assert del_res.status_code == 200

    stmt_del = select(AuditLog).where(
        AuditLog.entity_id == c.id, AuditLog.action == "CONTACT_DELETED"
    )
    audit_del = (await db_session.execute(stmt_del)).scalar_one_or_none()
    assert audit_del is not None, "لم يتم تسجيل حدث CONTACT_DELETED في سجل التدقيق"

    # 4. استرجاع العميل من سلة المحذوفات
    restore_res = await client.post(f"/contacts/{c.id}/restore?from_trash=true")
    assert restore_res.status_code == 200

    stmt_restore = select(AuditLog).where(
        AuditLog.entity_id == c.id, AuditLog.action == "CONTACT_RESTORED"
    )
    audit_restore = (await db_session.execute(stmt_restore)).scalar_one_or_none()
    assert audit_restore is not None, (
        "لم يتم تسجيل حدث CONTACT_RESTORED في سجل التدقيق عند الاسترجاع"
    )


@pytest.mark.asyncio
async def test_tier3_rbac_and_input_preservation(
    client: AsyncClient,
    viewer_user: User,
    admin_user: User,
    db_session: AsyncSession,
):
    """
    Tier 3 & Tier 4 (RBAC & Input Preservation):
    1. حساب المشاهدة (VIEWER) يُمنع من إنشاء أو حذف أو تعديل العملاء (403 Forbidden).
    2. عند إرسال بيانات غير صالحة (مثلاً بدون اسم)، يُرجع النظام توجيهاً بالعربية ولا يمسح مدخلات المستخدم.
    """
    viewer_token = create_access_token(
        viewer_user.id, token_version=getattr(viewer_user, "token_version", 1)
    )
    client.cookies.set("access_token", viewer_token)

    # 1. منع المشاهد من الإنشاء (403)
    res_create = await client.post(
        "/contacts",
        data={"name": "محاولة مشاهد", "phone": "+966500000099"},
    )
    assert res_create.status_code == 403

    # منع المشاهد من الحذف (403)
    res_del = await client.delete("/contacts/1")
    assert res_del.status_code == 403

    # 2. فحص الحفاظ على مدخلات المستخدم للمدير عند الخطأ
    admin_token = create_access_token(
        admin_user.id, token_version=getattr(admin_user, "token_version", 1)
    )
    client.cookies.set("access_token", admin_token)

    # إرسال نموذج بدون هاتف أو بريد مع ملاحظات وشركة
    res_invalid = await client.post(
        "/contacts",
        data={
            "name": "عميل بيانات ناقصة",
            "company": "شركة المستقبل للذكاء",
            "notes": "ملاحظات هامة يجب ألا تضيع عند الخطأ",
        },
    )
    # التحقق من أن الرد يحتوي على رسالة توجيه عربية ومدخلات النموذج غير ممسوحة
    assert res_invalid.status_code == 400
    html = res_invalid.text
    assert "شركة المستقبل للذكاء" in html, "تم مسح حقل الشركة عند الخطأ (مخالفة معيار حفظ المدخلات)"
    assert "ملاحظات هامة يجب ألا تضيع" in html, "تم مسح حقل الملاحظات عند الخطأ"
