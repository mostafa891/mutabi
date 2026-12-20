import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from nexuscrm.core.database import async_session_factory
from nexuscrm.core.security import hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.interactions.models import Interaction, InteractionChannel
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowTriggerType,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("seed")


async def reset_and_seed():
    async with async_session_factory() as session:
        logger.info("🗑️ 1. تنظيف ومسح جميع البيانات القديمة من الجداول...")
        # مسح الجداول بترتيب المفاتيح الأجنبية
        await session.execute(text("TRUNCATE TABLE audit_logs RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE workflow_step_logs RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE workflow_runs RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE workflows RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE ticket_comments RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE ticket_embeddings RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE tickets RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE interaction_embeddings RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE interactions RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE deal_embeddings RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE deals RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE contact_embeddings RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE contacts RESTART IDENTITY CASCADE;"))
        await session.execute(text("TRUNCATE TABLE users RESTART IDENTITY CASCADE;"))
        await session.commit()
        logger.info("✅ تم مسح جميع الجداول بنجاح.")

        # 2. إنشاء المستخدمين
        logger.info("👤 2. إنشاء المستخدمين الأساسيين...")
        default_pwd = hash_password("admin123456")
        admin_user = User(
            email="admin@nexuscrm.com",
            hashed_password=default_pwd,
            full_name="مدير النظام (Admin)",
            role=UserRole.ADMIN,
            is_active=True,
        )
        sara_user = User(
            email="sara@nexuscrm.com",
            hashed_password=default_pwd,
            full_name="سارة القحطاني (دعم فني)",
            role=UserRole.AGENT,
            is_active=True,
        )
        khalid_user = User(
            email="khalid@nexuscrm.com",
            hashed_password=default_pwd,
            full_name="خالد المنصور (مسؤول مبيعات)",
            role=UserRole.AGENT,
            is_active=True,
        )
        omar_user = User(
            email="omar@nexuscrm.com",
            hashed_password=default_pwd,
            full_name="عمر الدوسري (أخصائي جودة)",
            role=UserRole.AGENT,
            is_active=True,
        )
        session.add_all([admin_user, sara_user, khalid_user, omar_user])
        await session.flush()
        logger.info("✅ تم إنشاء 4 مستخدمين.")

        # 3. إنشاء جهات الاتصال (Contacts)
        logger.info("🏢 3. إنشاء جهات اتصال ومؤسسات سعودية واقعية...")
        now = datetime.now(UTC)

        contacts_data = [
            {
                "name": "عبدالرحمن بن فهد السديري",
                "company": "شركة ركاز للاستثمار والتطوير العقاري",
                "job_title": "الرئيس التنفيذي للمشاريع",
                "phone": "+966501234567",
                "email": "alsudairi@rikaz-estate.sa",
                "stage": ContactStage.NEGOTIATION,
                "source": ContactSource.WEBSITE,
                "priority": "high",
                "notes": "مهتم بالربط السحابي وإدارة محافظ المجمعات السكنية في شمال الرياض.",
                "owner": khalid_user,
            },
            {
                "name": "م. فيصل التميمي",
                "company": "مجموعة الفنار للصناعات والتقنية",
                "job_title": "مدير سلاسل الإمداد",
                "phone": "+966552345678",
                "email": "faisal.t@alfanar-tech.sa",
                "stage": ContactStage.PROPOSAL,
                "source": ContactSource.EMAIL,
                "priority": "high",
                "notes": "طلب عرض أسعار مخصص لـ 50 مستخدم وربط الـ ERP مع NexusCRM.",
                "owner": khalid_user,
            },
            {
                "name": "نورة بنت عبدالله الشمري",
                "company": "شركة أفق السحاب لحلول الحوسبة",
                "job_title": "مديرة العمليات والتحول الرقمي",
                "phone": "+966543456789",
                "email": "noura.sh@ofooq-cloud.com",
                "stage": ContactStage.WON,
                "source": ContactSource.WHATSAPP,
                "priority": "high",
                "notes": "تم توقيع العقد السنوي بنجاح؛ بحاجة لتدريب الفريق على لوحات الكانبان.",
                "owner": admin_user,
            },
            {
                "name": "سلطان بن محمد الغامدي",
                "company": "شركة المدى للخدمات اللوجستية والتوزيع",
                "job_title": "المدير اللوجستي العام",
                "phone": "+966564567890",
                "email": "sultan@mada-logistics.sa",
                "stage": ContactStage.QUALIFIED,
                "source": ContactSource.PHONE,
                "priority": "medium",
                "notes": "يحتاج ربط التتبع اللحظي للشحنات عبر Webhook مع التذاكر الآلية.",
                "owner": khalid_user,
            },
            {
                "name": "د. ريم بنت عبدالعزيز العتيبي",
                "company": "مركز العناية الطبية المتقدمة",
                "job_title": "مديرة تجربة المرضى والخدمات",
                "phone": "+966575678901",
                "email": "dr.reem@advanced-care.sa",
                "stage": ContactStage.LEAD,
                "source": ContactSource.WEBSITE,
                "priority": "medium",
                "notes": "استفسار مبدئي عبر الموقع حول جدولة المواعيد والتذكير عبر واتساب.",
                "owner": omar_user,
            },
            {
                "name": "طارق بن خالد الزهراني",
                "company": "منصة نماء للتجارة الإلكترونية",
                "job_title": "مسؤول بوابات الدفع والتكامل",
                "phone": "+966586789012",
                "email": "tariq@namaa-commerce.com",
                "stage": ContactStage.LOST,
                "source": ContactSource.MANUAL,
                "priority": "low",
                "notes": "فضلوا الاعتماد على نظامهم الداخلي مؤقتاً لعدم جاهزية فريقهم التقني.",
                "owner": khalid_user,
            },
            {
                "name": "هند بنت سالم الدوسري",
                "company": "شركة المسار الدولية للمحاماة والاستشارات",
                "job_title": "الشريك الإداري",
                "phone": "+966597890123",
                "email": "hind@almasar-law.sa",
                "stage": ContactStage.QUALIFIED,
                "source": ContactSource.EMAIL,
                "priority": "medium",
                "notes": "متابعة تذاكر القضايا والاستشارات وسرية البيانات المشفرة.",
                "owner": admin_user,
            },
            {
                "name": "ماجد بن إبراهيم الصالح",
                "company": "شركة القمة للمقاولات العامة",
                "job_title": "مدير العقود والمشتريات",
                "phone": "+966508901234",
                "email": "m.alsaleh@qimmah-contracting.sa",
                "stage": ContactStage.PROPOSAL,
                "source": ContactSource.WEBSITE,
                "priority": "high",
                "notes": "دراسة العرض المالي لتراخيص 15 مهندساً ميدانياً.",
                "owner": khalid_user,
            },
        ]

        contacts = []
        for cd in contacts_data:
            contact = Contact(
                name=cd["name"],
                company=cd["company"],
                job_title=cd["job_title"],
                phone=cd["phone"],
                email=cd["email"],
                stage=cd["stage"],
                source=cd["source"],
                priority=cd["priority"],
                notes=cd["notes"],
                owner_id=cd["owner"].id,
                created_at=now - timedelta(days=5),
            )
            contacts.append(contact)
            session.add(contact)

        await session.flush()
        logger.info(f"✅ تم إنشاء {len(contacts)} عملاء موثوقين ومكتملي البيانات.")

        # 4. إنشاء صفقات خط المبيعات (Deals / Pipeline)
        logger.info("💰 4. إنشاء صفقات الكانبان...")
        deals_data = [
            (
                "ترقية باقة المؤسسات السنوية Enterprise",
                Decimal("180000.00"),
                ContactStage.WON,
                contacts[2],
                admin_user,
                100,
            ),
            (
                "تكامل نظام ERP وإدارة أسطول الشاحنات",
                Decimal("95000.00"),
                ContactStage.NEGOTIATION,
                contacts[0],
                khalid_user,
                80,
            ),
            (
                "ربط أتمتة الرسائل وخدمات الدعم الفني",
                Decimal("45000.00"),
                ContactStage.PROPOSAL,
                contacts[1],
                khalid_user,
                60,
            ),
            (
                "تراخيص نظام إدارة عقود المقاولات",
                Decimal("65000.00"),
                ContactStage.PROPOSAL,
                contacts[7],
                khalid_user,
                50,
            ),
            (
                "حزمة إدارة تتبع الشحنات والعملاء اللوجستية",
                Decimal("35000.00"),
                ContactStage.QUALIFIED,
                contacts[3],
                khalid_user,
                40,
            ),
            (
                "نظام حجز وتنبيهات العيادات الطبية",
                Decimal("28000.00"),
                ContactStage.LEAD,
                contacts[4],
                omar_user,
                20,
            ),
            (
                "تكامل متجر إلكتروني وبوابة سداد",
                Decimal("50000.00"),
                ContactStage.LOST,
                contacts[5],
                khalid_user,
                0,
            ),
            (
                "اشتراك إدارة قضايا الاستشارات القانونية",
                Decimal("32000.00"),
                ContactStage.QUALIFIED,
                contacts[6],
                admin_user,
                35,
            ),
        ]

        for idx, (title, val, stage, contact, owner, prob) in enumerate(deals_data):
            next_action = None
            entered_at = now - timedelta(days=3)
            if idx == 2:
                # صفقة في مرحلة العرض متأخرة المتابعة بـ 5 أيام (تظهر في تآكل الاحتمالية وتنبيهات الصباح)
                next_action = (now - timedelta(days=5)).replace(tzinfo=None)
                entered_at = now - timedelta(days=25)
            elif idx == 3:
                # صفقة متابعة مستحقة اليوم في قمرة الصباح
                next_action = (now - timedelta(hours=2)).replace(tzinfo=None)
                entered_at = now - timedelta(days=10)
            elif stage not in (ContactStage.WON, ContactStage.LOST):
                next_action = (now + timedelta(days=2 + idx)).replace(tzinfo=None)

            deal = Deal(
                title=title,
                value=val,
                currency="SAR",
                stage=stage,
                lost_reason="تم اختيار مزود محلي بتكلفة أقل" if stage == ContactStage.LOST else None,
                contact_id=contact.id,
                assigned_to_user_id=owner.id,
                probability=prob,
                next_action_at=next_action,
                stage_entered_at=entered_at,
                expected_close_date=(now + timedelta(days=20)).replace(tzinfo=None),
                created_at=entered_at,
            )
            session.add(deal)

        await session.flush()
        logger.info("✅ تم إنشاء صفقات الكانبان بمختلف المراحل والقيم المالية.")

        # 5. إنشاء تذاكر الدعم الفني الواقعية (Tickets)
        logger.info("🎫 5. إنشاء تذاكر الدعم الفني مع مواعيد SLA متنوعة...")
        tickets_data = [
            (
                "تعطل بوابة الدفع مدى عند تسوية الفواتير الإلكترونية",
                "يواجه العملاء رسالة خطأ 502 عند محاولة إتمام عمليات السداد ببطاقات مدى، وتم رصد أكثر من 6 محاولات فاشلة خلال الساعة الماضية.",
                TicketPriority.URGENT,
                TicketStatus.OPEN,
                contacts[0],
                sara_user,
                now - timedelta(hours=5),  # SLA متأخرة! (Urgent = 4h)
            ),
            (
                "توقف إرسال إشعارات الواتساب التلقائية للصفقات الرابحة",
                "المسار التلقائي لا يرسل رسائل الترحيب للعملاء الجدد بعد ترقية مرحلة الصفقة إلى 'صفقة ناجحة'.",
                TicketPriority.URGENT,
                TicketStatus.IN_PROGRESS,
                contacts[2],
                sara_user,
                now - timedelta(hours=1),  # 3 ساعات متبقية
            ),
            (
                "طلب تصدير سجلات العملاء بتنسيق CSV متقدم",
                "العميل يرغب في تصدير التقرير المالي المجمع للصفقات للربع الثالث شاملاً الضرائب ومعرفات العملاء.",
                TicketPriority.HIGH,
                TicketStatus.OPEN,
                contacts[1],
                sara_user,
                now - timedelta(hours=8),
            ),
            (
                "استفسار عن الربط البرمجي عبر Webhook وتوثيق الـ API",
                "فريق المطورين لدى العميل بحاجة للتوثيق الخاص باستقبال إشارات تغيير حالة التذاكر فورياً في نظامهم.",
                TicketPriority.MEDIUM,
                TicketStatus.IN_PROGRESS,
                contacts[3],
                omar_user,
                now - timedelta(hours=14),
            ),
            (
                "إضافة حقول مخصصة لرقم السجل التجاري ورقم الضريبة",
                "طلب إضافة حقول جديدة تظهر في بطاقة جهة الاتصال لحفظ بيانات السجل التجاري والضريبي.",
                TicketPriority.LOW,
                TicketStatus.RESOLVED,
                contacts[6],
                sara_user,
                now - timedelta(days=2),
            ),
            (
                "طلب تعديل صلاحيات موظف في قسم الاستشارات",
                "تعديل الصلاحيات لتمكين موظف خدمة العملاء من قراءة الملاحظات دون تعديل المراحل المالية.",
                TicketPriority.LOW,
                TicketStatus.CLOSED,
                contacts[7],
                admin_user,
                now - timedelta(days=4),
            ),
        ]

        sla_map = {
            TicketPriority.URGENT: 4,
            TicketPriority.HIGH: 24,
            TicketPriority.MEDIUM: 48,
            TicketPriority.LOW: 72,
        }

        tickets = []
        for subj, desc, prio, stat, contact, assigned, created_dt in tickets_data:
            sla_deadline = created_dt + timedelta(hours=sla_map[prio])
            is_breached = (now > sla_deadline) and (
                stat in [TicketStatus.OPEN, TicketStatus.IN_PROGRESS]
            )

            ticket = Ticket(
                subject=subj,
                description=desc,
                priority=prio,
                status=stat,
                contact_id=contact.id,
                assigned_to_user_id=assigned.id,
                sla_deadline=sla_deadline,
                is_sla_breached=is_breached,
                created_at=created_dt,
                updated_at=created_dt,
            )
            tickets.append(ticket)
            session.add(ticket)

        await session.flush()

        # إضافة تعليقات داخلية للتذاكر
        session.add(
            TicketComment(
                ticket_id=tickets[0].id,
                user_id=sara_user.id,
                content="تم التواصل مع مزود بوابة الدفع، المشكلة في تحديث شهادة الأمان وجارٍ إصلاحها.",
                is_internal=True,
                created_at=now - timedelta(hours=3),
            )
        )
        session.add(
            TicketComment(
                ticket_id=tickets[1].id,
                user_id=sara_user.id,
                content="تحققنا من رصيد باقة الواتساب السحابية، الرصيد نشط وسنقوم بإعادة تشغيل عقدة الإرسال في المسار.",
                is_internal=False,
                created_at=now - timedelta(minutes=30),
            )
        )
        await session.flush()
        logger.info(
            f"✅ تم إنشاء {len(tickets)} تذاكر دعم فني واقعية مع تعليقاتها ومواعيد SLA دقيقة."
        )

        # 6. إنشاء تفاعلات العملاء (Interactions)
        logger.info("💬 6. إنشاء سجلات المحادثات والتفاعلات...")
        interactions_data = [
            (
                contacts[0],
                admin_user,
                InteractionChannel.MEETING,
                "اجتماع مناقشة متطلبات الربط السحابي",
                "تم عقد اجتماع مطول في مقر الشركة لمناقشة تسعيرة باقة المؤسسات وتحديد الجدول الزمني للتطبيق.",
            ),
            (
                contacts[1],
                khalid_user,
                InteractionChannel.EMAIL,
                "إرسال عرض الأسعار الفني والمالي",
                "تم إرسال الملف بصيغة PDF ومشاركة تفاصيل الدعم الفني المميز على مدار الساعة.",
            ),
            (
                contacts[2],
                sara_user,
                InteractionChannel.WHATSAPP,
                "تأكيد موعد الجلسة التدريبية للفريق",
                "أكدت الأستاذة نورة جاهزية 10 موظفين لحضور ورشة التدريب الافتراضية يوم الخميس القادم.",
            ),
            (
                contacts[3],
                khalid_user,
                InteractionChannel.PHONE,
                "مكالمة هاتفية حول تجربة Webhooks",
                "تم استعراض كيفية إرسال إشعارات الشحن عبر واجهة برمجة التطبيقات بنجاح.",
            ),
            (
                contacts[4],
                omar_user,
                InteractionChannel.WHATSAPP,
                "الرد على استفسار المواعيد والأسعار",
                "تمت الإجابة عن شروط الاشتراك وباقات التذكير بالرسائل القصيرة والواتساب.",
            ),
        ]

        for cont, usr, chan, sum_text, raw_text in interactions_data:
            inter = Interaction(
                contact_id=cont.id,
                user_id=usr.id,
                channel=chan,
                summary=sum_text,
                raw_text=raw_text,
                created_at=now - timedelta(days=2),
            )
            session.add(inter)

        await session.flush()
        logger.info("✅ تم إنشاء تفاعلات العملاء بمختلف القنوات.")

        # 7. إنشاء مسارات العمل الذكية (Workflows)
        logger.info("⚡ 7. إنشاء مسارات الأتمتة التفاعلية...")
        wf_graph_welcome = {
            "nodes": [
                {
                    "id": "node_1",
                    "type": "trigger",
                    "name": "بداية: تسجيل عميل جديد",
                    "data": {"trigger_type": "contact.created"},
                    "position": {"x": 100, "y": 180},
                },
                {
                    "id": "node_2",
                    "type": "action",
                    "name": "إرسال رسالة ترحيب واتساب",
                    "data": {"action_type": "whatsapp.send", "template": "welcome_vip"},
                    "position": {"x": 380, "y": 180},
                },
                {
                    "id": "node_3",
                    "type": "delay",
                    "name": "انتظار 24 ساعة",
                    "data": {"duration": 24, "unit": "hours"},
                    "position": {"x": 660, "y": 180},
                },
                {
                    "id": "node_4",
                    "type": "action",
                    "name": "إنشاء تذكرة متابعة مع مسؤول المبيعات",
                    "data": {"action_type": "ticket.create", "priority": "medium"},
                    "position": {"x": 940, "y": 180},
                },
            ],
            "connections": [
                {"from": "node_1", "to": "node_2", "output_index": 0, "input_index": 0},
                {"from": "node_2", "to": "node_3", "output_index": 0, "input_index": 0},
                {"from": "node_3", "to": "node_4", "output_index": 0, "input_index": 0},
            ],
        }

        wf1 = Workflow(
            name="مسار الترحيب التلقائي بالعميل الجديد والمتابعة",
            description="يرسل رسالة واتساب ترحيبية فور تسجيل العميل، ثم ينشئ تذكرة متابعة بعد 24 ساعة لمسؤول المبيعات.",
            trigger_type=WorkflowTriggerType.CONTACT_CREATED,
            workflow_graph=wf_graph_welcome,
            is_active=True,
            created_by_user_id=admin_user.id,
            created_at=now - timedelta(days=1),
        )

        wf2 = Workflow(
            name="مسار تصعيد تذاكر الدعم الفني العاجلة المتأخرة",
            description="عند خرق مهلة الـ SLA لتذكرة عاجلة، يتم تنبيه رئيس الفريق ونقل التذكرة للمراجعة الفورية.",
            trigger_type=WorkflowTriggerType.TICKET_SLA_BREACHED,
            workflow_graph={
                "nodes": [
                    {
                        "id": "node_1",
                        "type": "trigger",
                        "name": "مشغل: خرق موعد الـ SLA",
                        "data": {"trigger_type": "ticket.sla_breached"},
                        "position": {"x": 120, "y": 160},
                    },
                    {
                        "id": "node_2",
                        "type": "condition",
                        "name": "التحقق من أولوية التذكرة: عاجلة جداً",
                        "data": {"field": "priority", "operator": "eq", "value": "urgent"},
                        "position": {"x": 420, "y": 160},
                    },
                    {
                        "id": "node_3",
                        "type": "action",
                        "name": "إرسال تنبيه عاجل لمدير النظام",
                        "data": {"action_type": "notification.broadcast"},
                        "position": {"x": 740, "y": 160},
                    },
                ],
                "connections": [
                    {"from": "node_1", "to": "node_2", "output_index": 0, "input_index": 0},
                    {"from": "node_2", "to": "node_3", "output_index": 0, "input_index": 0},
                ],
            },
            is_active=True,
            created_by_user_id=admin_user.id,
            created_at=now - timedelta(hours=12),
        )

        session.add_all([wf1, wf2])
        await session.flush()

        # إضافة جلسة تشغيل سابقة للمسار
        session.add(
            WorkflowRun(
                workflow_id=wf1.id,
                contact_id=contacts[0].id,
                status=WorkflowRunStatus.COMPLETED,
                current_node_id="node_4",
                context_data={"contact_id": contacts[0].id, "name": contacts[0].name},
            )
        )

        await session.commit()
        logger.info(
            "🎉 تم الانتهاء بنجاح تام من إعادة بناء وتهيئة قاعدة البيانات ببيانات واقعية ونظيفة بنسبة 100%!"
        )


if __name__ == "__main__":
    asyncio.run(reset_and_seed())
