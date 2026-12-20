"""
Mutabi / NexusCRM Enterprise Data Seeder:
Populates the database with realistic sample data for E2E testing and local evaluation:
- 4 users (1 Root, 1 Admin, 2 Agents)
- 50 contacts with Saudi (+966) and UAE (+971) phone numbers
- 30 SAR deals distributed across all 6 pipeline stages
- 20 support tickets with varied statuses, priorities, and SLA deadlines
- 15 customer interactions
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import random

from sqlalchemy import select
from nexuscrm.core.database import async_session_factory
from nexuscrm.core.security import hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.interactions.models import Interaction, InteractionChannel
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus


ARABIC_NAMES = [
    ("سلطان العتيبي", "شركة الرواد للتقنية", "مدير المشتريات"),
    ("عبدالعزيز القحطاني", "مجموعة الأفق القابضة", "المدير التنفيذي"),
    ("نورة الغامدي", "مستشفى الرعاية المتقدمة", "رئيسة العمليات"),
    ("محمد الدوسري", "شركة البناء الحديث للمقاولات", "مدير المشاريع"),
    ("سارة الشهري", "وكالة الإبداع الرقمي", "مديرة التسويق"),
    ("فهد الحربي", "مؤسسة اللوجستيات المتكاملة", "مدير سلاسل الإمداد"),
    ("مريم المطيري", "شركة الاستشارات المالية الدولية", "المستشار المالي الأول"),
    ("خالد الشمري", "مجموعة الضيافة الفندقية", "مدير المبيعات والتسويق"),
    ("ريم الزهراني", "أكاديمية المعرفة الرقمية", "مديرة التدريب والتطوير"),
    ("فيصل السبيعي", "شركة الطاقة المتجددة", "كبير مهندسي النظم"),
    ("جمانة المالكي", "شركة الحلول السحابية", "رئيسة قطاع التقنية CTO"),
    ("وليد الخالدي", "مصنع الخليج للصناعات البلاستيكية", "مدير المشتريات والمصانع"),
    ("هدى التميمي", "مؤسسة الرؤية القانونية", "محامية ومستشارة عقود"),
    ("طارق العنزي", "شركة النقل البري السريع", "مدير العمليات اللوجستية"),
    ("منى المنصوري", "مجموعة دبي للاستثمار", "مديرة المحفظة الاستثمارية"),
    ("ياسر الشريف", "شركة الأدوية المتحدة", "مدير المبيعات الإقليمي"),
    ("لولوة النعيمي", "شركة أبحاث السوق والذكاء التجاري", "باحثة أولى"),
    ("بندر الرويلي", "شركة الأمن السيبراني المتقدم", "استشاري حماية البيانات"),
    ("شهد البلوي", "شركة السياحة والسفر العالمية", "مديرة علاقات كبار العملاء"),
    ("نايف الفاسي", "مجموعة التجزئة والأزياء", "مدير العمليات التجارية"),
]


async def seed_data():
    async with async_session_factory() as session:
        print("🌱 بدء بذر البيانات المؤسسية لنظام NexusCRM...")

        # 1. إنشاء المستخدمين الأساسيين
        users_map: dict[str, User] = {}
        users_to_create = [
            ("admin@nexuscrm.com", "مدير النظام الرئيسي", UserRole.ROOT, "admin123456"),
            (
                "manager@nexuscrm.com",
                "أحمد الشريف - مدير المبيعات",
                UserRole.ADMIN,
                "manager123456",
            ),
            ("agent1@nexuscrm.com", "سعد الدوسري - مندوب مبيعات", UserRole.AGENT, "agent123456"),
            ("agent2@nexuscrm.com", "فاطمة النجار - أخصائية دعم", UserRole.AGENT, "agent123456"),
        ]

        for email, name, role, pwd in users_to_create:
            stmt = select(User).where(User.email == email)
            existing = (await session.execute(stmt)).scalar_one_or_none()
            if not existing:
                user = User(
                    email=email,
                    hashed_password=hash_password(pwd),
                    full_name=name,
                    role=role,
                    is_active=True,
                    is_verified=True,
                )
                session.add(user)
                await session.flush()
                users_map[email] = user
                print(f"  ✓ تم إنشاء المستخدم: {email} ({role.value})")
            else:
                users_map[email] = existing

        agent1 = users_map.get("agent1@nexuscrm.com")
        agent2 = users_map.get("agent2@nexuscrm.com")
        owner_ids = (
            [agent1.id, agent2.id] if agent1 and agent2 else [users_map["admin@nexuscrm.com"].id]
        )

        # 2. إنشاء 50 عميل
        contacts: list[Contact] = []
        for i in range(1, 51):
            name_tuple = ARABIC_NAMES[(i - 1) % len(ARABIC_NAMES)]
            full_name = f"{name_tuple[0]} {i if i > len(ARABIC_NAMES) else ''}".strip()
            company = name_tuple[1]
            job_title = name_tuple[2]

            phone = f"+96650{i:06d}" if i % 2 == 0 else f"+97150{i:06d}"
            email = f"client{i}@corp{i % 10}.com"
            source = list(ContactSource)[i % len(ContactSource)]
            stage = list(ContactStage)[i % len(ContactStage)]

            stmt = select(Contact).where(Contact.email == email)
            existing_c = (await session.execute(stmt)).scalar_one_or_none()
            if not existing_c:
                c = Contact(
                    name=full_name,
                    phone=phone,
                    email=email,
                    company=company,
                    job_title=job_title,
                    source=source,
                    stage=stage,
                    owner_id=random.choice(owner_ids),
                    notes=f"عميل مؤسسي مهم مسجل في قاعدة البيانات للفرع رقم {i}",
                    custom_fields={
                        "industry": "Technology",
                        "vip_level": "Tier-1" if i % 5 == 0 else "Standard",
                    },
                )
                session.add(c)
                contacts.append(c)
            else:
                contacts.append(existing_c)

        await session.flush()
        print(f"  ✓ تم تجهيز {len(contacts)} جهة اتصال.")

        # 3. إنشاء 30 صفقة في مسار المبيعات
        deals_stages = [
            ContactStage.LEAD,
            ContactStage.QUALIFIED,
            ContactStage.PROPOSAL,
            ContactStage.NEGOTIATION,
            ContactStage.WON,
            ContactStage.LOST,
        ]

        now = datetime.now(UTC)
        deal_count = 0
        for i in range(30):
            contact = contacts[i % len(contacts)]
            stage = deals_stages[i % len(deals_stages)]
            val = Decimal(f"{random.randint(15, 450) * 1000}.00")

            # صفقات متابعات اليوم المستحقة والراكدة
            if i % 5 == 0:
                next_action = now - timedelta(hours=2)  # مستحقة الآن ومتأخرة ساعتين
            elif i % 5 == 1:
                next_action = now + timedelta(days=1)  # مستحقة غداً
            else:
                next_action = None

            ref_id = f"DL-2026-{i + 101:03d}"
            stmt = select(Deal).where(Deal.reference_id == ref_id)
            existing_d = (await session.execute(stmt)).scalar_one_or_none()
            if not existing_d:
                deal = Deal(
                    title=f"مشروع توريد وتكامل أنظمة {contact.company}",
                    reference_id=ref_id,
                    value=val,
                    currency="SAR",
                    stage=stage,
                    probability=100
                    if stage == ContactStage.WON
                    else (0 if stage == ContactStage.LOST else 50 + (i % 4) * 10),
                    contact_id=contact.id,
                    assigned_to_user_id=contact.owner_id,
                    next_action_at=next_action,
                    notes="تمت مناقشة بنود العقد المالي مع العميل والجدول الزمني للتوريد.",
                    lost_reason="ارتفاع التكلفة مقارنة بالميزانية المعتمدة"
                    if stage == ContactStage.LOST
                    else None,
                )
                session.add(deal)
                deal_count += 1

        await session.flush()
        print(f"  ✓ تم إنشاء {deal_count} صفقة موزعة على مراحل الكانبان الست.")

        # 4. إنشاء 20 تذكرة دعم فني ومؤشرات SLA
        ticket_priorities = [
            TicketPriority.LOW,
            TicketPriority.MEDIUM,
            TicketPriority.HIGH,
            TicketPriority.URGENT,
        ]
        ticket_statuses = [
            TicketStatus.OPEN,
            TicketStatus.IN_PROGRESS,
            TicketStatus.PENDING_CUSTOMER,
            TicketStatus.RESOLVED,
        ]

        ticket_count = 0
        for i in range(20):
            contact = contacts[(i + 5) % len(contacts)]
            priority = ticket_priorities[i % len(ticket_priorities)]
            status = ticket_statuses[i % len(ticket_statuses)]

            # تواريخ SLA متنوعة (بعضها مخترق، بعضها حرج، وبعضها سليم)
            if i % 4 == 0:
                deadline = now - timedelta(hours=3)  # مخترق متأخر 3 ساعات
                is_breached = True
            elif i % 4 == 1:
                deadline = now + timedelta(hours=1)  # حرج أقل من ساعتين
                is_breached = False
            else:
                deadline = now + timedelta(hours=24)  # سليم
                is_breached = False

            t = Ticket(
                subject=f"طلب دعم فني #{i + 101}: استفسار بخصوص الربط السحابي لـ {contact.company}",
                description="يواجه الفريق التقني لدى العميل استفسارات تتعلق بتوصيل الـ Webhooks وقواعد الأمان.",
                status=status,
                priority=priority,
                contact_id=contact.id,
                assigned_to_id=contact.owner_id,
                sla_deadline=deadline,
                is_sla_breached=is_breached,
            )
            session.add(t)
            ticket_count += 1

        # 5. إضافة تفاعلات لتايم لاين العملاء
        for i in range(15):
            contact = contacts[i]
            session.add(
                Interaction(
                    contact_id=contact.id,
                    channel=InteractionChannel.PHONE if i % 2 == 0 else InteractionChannel.WHATSAPP,
                    summary=f"مكالمة متابعة العرض المالي مع {contact.name}",
                    raw_text=f"تم الاتصال بالسيد {contact.name} ومناقشة تفاصيل العرض الفني، وأبدى اهتماماً كبيراً بالمميزات الإضافية.",
                    user_id=contact.owner_id,
                )
            )

        await session.commit()
        print("✅ تم حفظ كافة البيانات المؤسسية بنجاح داخل قاعدة البيانات!")


if __name__ == "__main__":
    asyncio.run(seed_data())
