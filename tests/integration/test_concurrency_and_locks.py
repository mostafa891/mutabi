"""
اختبارات التزامن والسباقات وأقفال قواعد البيانات (Concurrency & Race Conditions Suite).
مستوحاة من معايير Cal.com و PostHog و OWASP ASVS V11.1:
- منع تكرار الصفقات عند النقر المزدوج (Double-Submit / TOCTOU Race Condition).
- التحقق من اتساق قفل السطور (Row-Level Locking via SELECT ... FOR UPDATE).
- منع الاستهلاك المزدوج لأكواد الطوارئ (Backup Codes Double-Spend Prevention).
- ذريّة النافذة المنزلقة في الـ Rate Limiter عند إطلاق عشرات الطلبات في نفس اللحظة.
- سباق التعديل المتزامن على مراحل الصفقات في مسار الكانبان (Kanban Stage Race).
"""

import asyncio
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from nexuscrm.core.config import settings
from nexuscrm.core.exceptions import InvalidCredentialsError
from nexuscrm.core.limiter import check_rate_limit, limiter
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.service import auth_service
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.schemas import DealCreate
from nexuscrm.modules.pipeline.service import deal_service

concurrency_engine = create_async_engine(
    settings.DATABASE_URL,
    poolclass=NullPool,
)


# ==============================================================================
# 1. Double-Submit / TOCTOU Race on Deal Creation
# ==============================================================================


@pytest.mark.asyncio
async def test_concurrency_double_submit_deal_creation_serialized():
    """
    التحقق من منع إنشاء صفقتين مفتوحتين بنفس العنوان لنفس العميل في حالة النقر المزدوج:
    عند إطلاق عمليتي إنشاء في نفس اللحظة عبر معالجين مستقلين يمتلك كل منهما اتصاله الخاص،
    يجب أن تنجح عملية واحدة فقط، وتفشل العملية الأخرى بـ ValueError عبر قفل السطر.
    """
    contact_id = None
    # 1. تجهيز العميل في اتصال منفصل وحفظه ليكون مرئياً عبر PostgreSQL MVCC
    async with concurrency_engine.connect() as setup_conn:
        async with AsyncSession(bind=setup_conn, expire_on_commit=False) as setup_sess:
            contact = Contact(
                name="عميل سباق الصفقات المتزامن",
                stage=ContactStage.LEAD,
                is_deleted=False,
            )
            setup_sess.add(contact)
            await setup_sess.commit()
            contact_id = contact.id

    try:
        deal_payload = DealCreate(
            title="صفقة حصرية متزامنة",
            value=Decimal("50000"),
            currency="SAR",
            stage=ContactStage.LEAD,
            contact_id=contact_id,
        )

        async def attempt_create(label: str):
            async with concurrency_engine.connect() as conn:
                async with AsyncSession(bind=conn, expire_on_commit=False) as sess:
                    try:
                        deal = await deal_service.create_deal(sess, deal_payload)
                        await sess.commit()
                        return ("SUCCESS", label, deal.id)
                    except ValueError as err:
                        await sess.rollback()
                        return ("DUPLICATE_REJECTED", label, str(err))
                    except Exception as err:
                        await sess.rollback()
                        return ("ERROR", label, str(err))

        # إطلاق الطلبين في نفس اللحظة عبر اتصالين مستقلين
        res1, res2 = await asyncio.gather(attempt_create("Req-1"), attempt_create("Req-2"))
        statuses = [res1[0], res2[0]]

        # التأكد من نجاح معاملة واحدة بالضبط ورفض الأخرى كصفقة مكررة
        assert "SUCCESS" in statuses
        assert "DUPLICATE_REJECTED" in statuses
        assert statuses.count("SUCCESS") == 1
        assert statuses.count("DUPLICATE_REJECTED") == 1

    finally:
        if contact_id:
            async with concurrency_engine.connect() as cleanup_conn:
                async with AsyncSession(bind=cleanup_conn, expire_on_commit=False) as cleanup_sess:
                    await cleanup_sess.execute(delete(Deal).where(Deal.contact_id == contact_id))
                    await cleanup_sess.execute(delete(Contact).where(Contact.id == contact_id))
                    await cleanup_sess.commit()


# ==============================================================================
# 2. Backup Codes Double-Spend Prevention
# ==============================================================================


@pytest.mark.asyncio
async def test_concurrency_backup_code_double_spend_prevention():
    """
    التحقق من منع استهلاك كود طوارئ واحد لمرتين في نفس المللي ثانية (Double-Spend):
    عند استخدام جلستين متزامنتين لنفس كود الطوارئ،
    قفل السطر SELECT ... FOR UPDATE يجبر إحداهما على انتظار الأخرى، فتفشل الثانية.
    """
    user_id = None
    async with concurrency_engine.connect() as setup_conn:
        async with AsyncSession(bind=setup_conn, expire_on_commit=False) as setup_sess:
            user = User(
                email=f"concurrent_2fa_{uuid.uuid4().hex[:8]}@nexuscrm.com",
                hashed_password="hashed_secret_password",
                full_name="مستخدم سباق المصادقة",
                role=UserRole.AGENT,
                is_active=True,
                is_2fa_enabled=True,
                totp_secret="JBSWY3DPEHPK3PXP",
                backup_codes=["SPEND_ONCE_CODE", "RESERVE_CODE"],
            )
            setup_sess.add(user)
            await setup_sess.commit()
            user_id = user.id

    try:

        async def attempt_verify(label: str):
            async with concurrency_engine.connect() as conn:
                async with AsyncSession(bind=conn, expire_on_commit=False) as sess:
                    try:
                        u, is_backup = await auth_service.verify_2fa_login(
                            sess, user_id=user_id, code="SPEND_ONCE_CODE"
                        )
                        await sess.commit()
                        return ("SUCCESS", label, is_backup)
                    except InvalidCredentialsError:
                        await sess.rollback()
                        return ("REJECTED", label, "Invalid credentials or code already used")
                    except Exception as err:
                        await sess.rollback()
                        return ("ERROR", label, str(err))

        res1, res2 = await asyncio.gather(attempt_verify("Client-A"), attempt_verify("Client-B"))
        statuses = [res1[0], res2[0]]

        # طلب واحد ينجح ويستهلك الكود والطلب الثاني يرفض قطعياً
        assert statuses.count("SUCCESS") == 1
        assert statuses.count("REJECTED") == 1

        # التأكد من حذف الكود من قاعدة البيانات
        async with concurrency_engine.connect() as verify_conn:
            async with AsyncSession(bind=verify_conn, expire_on_commit=False) as verify_sess:
                refreshed_user = await verify_sess.get(User, user_id)
                assert refreshed_user is not None
                assert "SPEND_ONCE_CODE" not in refreshed_user.backup_codes
                assert "RESERVE_CODE" in refreshed_user.backup_codes

    finally:
        if user_id:
            async with concurrency_engine.connect() as cleanup_conn:
                async with AsyncSession(bind=cleanup_conn, expire_on_commit=False) as cleanup_sess:
                    await cleanup_sess.execute(delete(User).where(User.id == user_id))
                    await cleanup_sess.commit()


# ==============================================================================
# 3. Rate Limiter Atomic Sliding Window Stress
# ==============================================================================


@pytest.mark.asyncio
async def test_concurrency_rate_limiter_lua_atomic_sliding_window():
    """
    التحقق من دقة وذرية سكربت Redis Lua للنافذة المنزلقة:
    إطلاق 20 طلباً متزامناً في نفس اللحظة عبر asyncio.gather ضد حد 5 طلبات/نافذة.
    يجب السماح بدقة لـ 5 طلبات فقط ورفض الـ 15 طلباً المتبقية دون أي تسريب.
    """
    limiter.reset()
    client_ip = "192.168.100.88"
    action_key = "concurrent_burst_action"
    limit = 5
    window_sec = 10

    # إطلاق 20 طلباً متزامناً بالمللي ثانية
    tasks = [
        check_rate_limit(
            client_id=client_ip,
            action=action_key,
            limit=limit,
            window_seconds=window_sec,
        )
        for _ in range(20)
    ]
    results = await asyncio.gather(*tasks)

    allowed_count = sum(1 for is_allowed, _, _ in results if is_allowed is True)
    blocked_count = sum(1 for is_allowed, _, _ in results if is_allowed is False)

    assert allowed_count == 5
    assert blocked_count == 15


# ==============================================================================
# 4. Parallel Kanban Stage Updates
# ==============================================================================


@pytest.mark.asyncio
async def test_concurrency_parallel_kanban_stage_transitions():
    """
    التحقق من اتساق مسار الكانبان عند تعديل مرحلة نفس الصفقة متزامناً:
    معاملتان تحاولان تغيير المرحلة إحداهما لـ WON والأخرى لـ LOST.
    يجب أن تنتهي المعاملتان بنجاح دون Deadlock، وتكون الحالة النهائية والنسبة متطابقتين.
    """
    contact_id = None
    deal_id = None
    async with concurrency_engine.connect() as setup_conn:
        async with AsyncSession(bind=setup_conn, expire_on_commit=False) as setup_sess:
            contact = Contact(
                name="عميل كانبان التزامني", stage=ContactStage.LEAD, is_deleted=False
            )
            setup_sess.add(contact)
            await setup_sess.commit()
            contact_id = contact.id

            deal = Deal(
                title="صفقة انتقال متزامن",
                value=Decimal("120000"),
                currency="SAR",
                stage=ContactStage.LEAD,
                probability=50,
                contact_id=contact_id,
                is_deleted=False,
            )
            setup_sess.add(deal)
            await setup_sess.commit()
            deal_id = deal.id

    try:

        async def transition(target_stage: ContactStage):
            async with concurrency_engine.connect() as conn:
                async with AsyncSession(bind=conn, expire_on_commit=False) as sess:
                    lost = "منافس بسعر أقل" if target_stage == ContactStage.LOST else None
                    updated = await deal_service.update_stage(
                        sess, deal_id, target_stage, lost_reason=lost
                    )
                    await sess.commit()
                    return updated.stage, updated.probability

        results = await asyncio.gather(
            transition(ContactStage.WON),
            transition(ContactStage.LOST),
            return_exceptions=True,
        )

        # التحقق من أن إحدى المعاملتين نجحت على الأقل وأنه لم يحدث Deadlock
        # (إذا نفذت WON أولاً، فإن حارس الأمان Invariant Guard يمنع تخفيضها إلى LOST ويرجع HTTPException 400 بشكل صحيح)
        successes = [r for r in results if not isinstance(r, Exception)]
        assert len(successes) >= 1, f"فشلت المعاملتان معاً: {results}"

        # جلب الصفقة بعد انتهاء المعاملتين للتأكد من اتساق الحالة ونسبة الاحتمالية
        async with concurrency_engine.connect() as verify_conn:
            async with AsyncSession(bind=verify_conn, expire_on_commit=False) as verify_sess:
                refreshed = await verify_sess.get(Deal, deal_id)
                assert refreshed is not None
                if refreshed.stage == ContactStage.WON:
                    assert refreshed.probability == 100
                elif refreshed.stage == ContactStage.LOST:
                    assert refreshed.probability == 0

    finally:
        async with concurrency_engine.connect() as cleanup_conn:
            async with AsyncSession(bind=cleanup_conn, expire_on_commit=False) as cleanup_sess:
                if deal_id:
                    await cleanup_sess.execute(delete(Deal).where(Deal.id == deal_id))
                if contact_id:
                    await cleanup_sess.execute(delete(Contact).where(Contact.id == contact_id))
                await cleanup_sess.commit()


# ==============================================================================
# 5. Soft-Delete vs. Deal Creation Concurrency
# ==============================================================================


@pytest.mark.asyncio
async def test_concurrency_soft_delete_vs_deal_creation():
    """
    التحقق من اتساق النظام عند محاولة حذف العميل في نفس لحظة ربط صفقة جديدة به:
    بفضل قفل السطر، إما تُنشأ الصفقة قبل الحذف، أو يُحذف العميل وتُرفض الصفقة بـ ContactNotFoundError.
    """
    from nexuscrm.core.exceptions import ContactNotFoundError

    contact_id = None
    async with concurrency_engine.connect() as setup_conn:
        async with AsyncSession(bind=setup_conn, expire_on_commit=False) as setup_sess:
            contact = Contact(name="عميل الحذف التزامني", stage=ContactStage.LEAD, is_deleted=False)
            setup_sess.add(contact)
            await setup_sess.commit()
            contact_id = contact.id

    try:

        async def delete_contact_task():
            async with concurrency_engine.connect() as conn:
                async with AsyncSession(bind=conn, expire_on_commit=False) as sess:
                    c = await sess.get(Contact, contact_id)
                    if c:
                        c.is_deleted = True
                        await sess.commit()
                    return "DELETED"

        async def create_deal_task():
            async with concurrency_engine.connect() as conn:
                async with AsyncSession(bind=conn, expire_on_commit=False) as sess:
                    try:
                        await deal_service.create_deal(
                            sess,
                            DealCreate(
                                title="صفقة أثناء الحذف",
                                value=Decimal("15000"),
                                currency="SAR",
                                stage=ContactStage.LEAD,
                                contact_id=contact_id,
                            ),
                        )
                        await sess.commit()
                        return "CREATED"
                    except ContactNotFoundError:
                        await sess.rollback()
                        return "ABORTED_CONTACT_NOT_FOUND"

        res_del, res_create = await asyncio.gather(delete_contact_task(), create_deal_task())

        assert res_del == "DELETED"
        assert res_create in ("CREATED", "ABORTED_CONTACT_NOT_FOUND")

    finally:
        async with concurrency_engine.connect() as cleanup_conn:
            async with AsyncSession(bind=cleanup_conn, expire_on_commit=False) as cleanup_sess:
                await cleanup_sess.execute(delete(Deal).where(Deal.contact_id == contact_id))
                await cleanup_sess.execute(delete(Contact).where(Contact.id == contact_id))
                await cleanup_sess.commit()
