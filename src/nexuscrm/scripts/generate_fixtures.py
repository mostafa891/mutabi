"""
Test Fixtures Generator:
Generates realistic CSV fixture files for integration and E2E tests:
1. `tests/fixtures/csv/enterprise_contacts_500.csv`
2. `tests/fixtures/csv/corrupted_contacts.csv`
"""

import csv
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent.parent / "tests" / "fixtures" / "csv"
FIXTURES_DIR.mkdir(parents=True, exist_ok=True)

FIRST_NAMES = [
    "محمد",
    "عبدالله",
    "سارة",
    "أحمد",
    "نورة",
    "خالد",
    "فاطمة",
    "سلطان",
    "مريم",
    "عمر",
    "ريم",
    "فيصل",
    "هدى",
    "طارق",
    "منى",
    "ياسر",
    "عبير",
    "سعود",
    "لولوة",
    "وليد",
    "شهد",
    "ماجد",
    "أسماء",
    "تركي",
    "رانيا",
    "فهد",
    "ليلى",
    "بندر",
    "جمانة",
    "نايف",
]

LAST_NAMES = [
    "العتيبي",
    "القحطاني",
    "الغامدي",
    "الدوسري",
    "الشهري",
    "الحربي",
    "المطيري",
    "الشمري",
    "الزهراني",
    "السبيعي",
    "المالكي",
    "الرويلي",
    "الخالدي",
    "التميمي",
    "البلوي",
    "العنزي",
    "المنصوري",
    "النعيمي",
    "الفاسي",
    "الشريف",
    "المصري",
    "النجار",
    "الحداد",
    "الشناوي",
]

COMPANIES = [
    "شركة الرواد الرقمية",
    "مؤسسة الأفق للتجارة",
    "مجموعة التقنية المتقدمة",
    "شركة النجم الساطع",
    "شركة الحلول اللوجستية",
    "مجموعة البناء الحديث",
    "شركة التطوير العقاري",
    "مؤسسة الابتكار الطبي",
    "شركة الخليج للاستشارات",
    "شركة النور للخدمات",
    "مؤسسة الأمان لأنظمة الطاقة",
    "شركة مدار السحاب",
]

JOB_TITLES = [
    "مدير تنفيذي",
    "مدير المشتريات",
    "مدير العمليات",
    "رئيس قطاع التقنية",
    "مدير التسويق",
    "مهندس مشاريع",
    "مدير مالي",
    "استشاري أعمال",
    "مشرف المبيعات",
    "أخصائي جودة",
]

STAGES = ["lead", "qualified", "proposal", "negotiation", "won"]
SOURCES = ["whatsapp", "website", "phone", "email", "manual"]


def generate_enterprise_500_csv():
    target_path = FIXTURES_DIR / "enterprise_contacts_500.csv"
    with open(target_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "الاسم",
                "رقم الجوال",
                "البريد الإلكتروني",
                "الشركة",
                "المسمى الوظيفي",
                "ملاحظات",
                "المرحلة",
                "المصدر",
            ]
        )

        for i in range(1, 501):
            fname = FIRST_NAMES[i % len(FIRST_NAMES)]
            lname = LAST_NAMES[(i * 3) % len(LAST_NAMES)]
            full_name = f"{fname} {lname}"
            company = COMPANIES[i % len(COMPANIES)]
            job = JOB_TITLES[i % len(JOB_TITLES)]
            stage = STAGES[i % len(STAGES)]
            source = SOURCES[i % len(SOURCES)]

            # أرقام خليجية ومحلية واقعية
            if i % 4 == 0:
                phone = f"+96650{i:06d}"
            elif i % 4 == 1:
                phone = f"+97150{i:06d}"
            elif i % 4 == 2:
                phone = f"+96590{i:06d}"
            else:
                phone = f"+2010{i:07d}"

            email = f"client{i}.{stage}@{company.split()[0].lower()}corp.com"
            notes = f"عميل استراتيجي تم التواصل معه في دورة المبيعات السنوية رقم {i}"

            writer.writerow([full_name, phone, email, company, job, notes, stage, source])

    print(f"✅ تم إنشاء: {target_path} (500 جهة اتصال مؤسسية نظيفة)")


def generate_corrupted_csv():
    target_path = FIXTURES_DIR / "corrupted_contacts.csv"
    with open(target_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["الاسم الكامل", "الهاتف", "البريد", "الشركة", "الوظيفة"])

        rows = [
            ["عميل صالح أول", "+966501112233", "valid1@example.com", "شركة الصلاح", "مدير"],
            ["", "+966509998877", "noname@example.com", "شركة بدون اسم", "موظف"],  # اسم مفقود
            [
                "عميل بريد فاسد",
                "+966502223344",
                "invalid-email-format",
                "شركة الفساد",
                "مشرف",
            ],  # إيميل بدون @
            [
                "عميل هاتف مكرر أ",
                "+966501112233",
                "dup1@example.com",
                "شركة التكرار",
                "مسؤول",
            ],  # هاتف مكرر مع السطر الأول
            ["عميل بدون هاتف أو بريد", "", "", "شركة الأشباح", "مستشار"],  # هاتف وبريد فارغان
            ["عميل صالح ثانٍ", "+971508889900", "valid2@uaebiz.ae", "مؤسسة دبي", "رئيس"],
            ["عميل بهاتف قصير جداً", "1234", "shortphone@test.com", "شركة الأرقام", "مهندس"],
            [
                "عميل بإيميل مكرر",
                "+966505556677",
                "valid2@uaebiz.ae",
                "شركة الإمارات",
                "وكيل",
            ],  # إيميل مكرر
        ]
        writer.writerows(rows)

    print(f"✅ تم إنشاء: {target_path} (ملف الحالات الشاذة والأخطاء لاختبار الصمود)")


if __name__ == "__main__":
    generate_enterprise_500_csv()
    generate_corrupted_csv()
