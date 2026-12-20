# NexusCRM Design System — الدليل المعتمد للتصميم (المطابق للكود الفعلي)

هذا الدليل هو المرجع الإلزامي الوحيد لكافة واجهات **NexusCRM** (بالتكامل مع [`tailwind.config.js`](file:///home/mostafa_m7/Desktop/nexuscrm/tailwind.config.js) وقواعد التنفيذ في [`AGENTS.md`](file:///home/mostafa_m7/Desktop/nexuscrm/AGENTS.md)).

---

## 1. الهوية البصرية ونظام الألوان (Titanium & Champagne Tokens)

ثيمات DaisyUI المعتمدة والمضبوطة في `tailwind.config.js`:

| Token | `nexus-light` | `nexus-dark` | الاستخدام الدلالي |
| :--- | :--- | :--- | :--- |
| `primary` / `primary-content` | `#18181b` / `#ffffff` | `#f4f4f5` / `#09090b` | زر الإجراء الرئيسي الأوحد في الشاشة |
| `secondary` / `secondary-content` | `#b45309` / `#ffffff` | `#f59e0b` / `#09090b` | إبرازات الشامبين الذهبي والتمييز الثانوي |
| `accent` / `accent-content` | `#6d28d9` / `#ffffff` | `#a78bfa` / `#09090b` | **حصري 100% لميزات AI Copilot والبحث الدلالي** |
| `base-100` | `#ffffff` | `#121316` | سطح البطاقات والجداول والأدراج |
| `base-200` | `#f1f2f4` | `#09090b` | خلفية مساحة العمل الرئيسية |
| `base-300` | `#dcdfe4` | `#27272a` | الحدود الدقيقة (`border-base-300`) |
| `base-content` | `#09090b` | `#f4f4f5` | النص الأساسي عالي التباين |
| `info` / `success` / `warning` / `error` | `#0369a1` / `#047857` / `#b45309` / `#be123c` | `#38bdf8` / `#10b981` / `#fbbf24` / `#f43f5e` | الحالات الدلالية والتنبيهات فقط |

- **الحدود والظلال:** اعتمد الحدود الدقيقة (`border border-base-300` أو `border-base-content/10`) مع `shadow-xs` أو بدون ظلال على البطاقات والجداول الثابتة؛ وتُحصر `shadow-md`/`shadow-xl` في الطبقات العائمة (Modals, Dropdowns, Drawers, Toasts).

---

## 2. التيبوغرافيا واللغة (Arabic RTL / English LTR & Bidi)

- **الخط الأساسي للواجهات:** `font-sans` (`'IBM Plex Sans Arabic', 'Inter', sans-serif`).
- **الخط الأحادي للأرقام والمبالغ:** `font-mono tabular-nums` (`'JetBrains Mono', monospace`).
  - **إلزامي على:** المعرفات (`#DL-101`, `#TCK-102`)، المبالغ المالية، النسب، الهواتف، التواريخ، ومؤقتات الـ SLA داخل `<bdi dir="ltr">` عبر ماكرو `macros/bidi.html`.
  - **ممنوع قطعياً:** وضع `font-mono` أو `letter-spacing` موجبة (`tracking-wide`, `tracking-wider`) على النصوص العربية لأنها تقطّع الحروف المتصلة.
- **الخصائص المنطقية الإلزامية:** استخدم `ms-*`, `me-*`, `ps-*`, `pe-*`, `border-s`, `border-e`, `text-start`, `text-end`, `start-*`, `end-*` بدلاً من `ml/mr/pl/pr/border-l/border-r/left/right` لدعم التبديل الفوري بين `dir="rtl"` و`dir="ltr"`.
- **المقياس الهجين:** `rem` لأحجام الخطوط والتباعد الرأسي (توافقاً مع WCAG 2.1)، و`px` للحدود (`1px`) والظلال وأبعاد الأيقونات الثابتة (`16x16`, `20x20`).

---

## 3. الحواف والكثافة البصرية (Density & Border Radius)

- **إعدادات ثيم DaisyUI:** `--rounded-box: 0.5rem` (8px)، `--rounded-btn: 0.375rem` (6px)، `--rounded-badge: 0.25rem` (4px).
- **للحاويات البارزة والبطاقات المستقلة/النوافذ:** يُسمح بـ `rounded-2xl` (16px) أو `rounded-xl` (12px)، وللجداول والحقول والأزرار بـ `rounded-lg` / `rounded-md`.
- **كثافة B2B SaaS:** التزم دائماً بـ `btn-sm` / `btn-xs`، `input-sm`، `select-sm`، `table-sm`، `menu-sm`، `checkbox-xs rounded`، وتجنب الأحجام الافتراضية الضخمة داخل الجداول.

---

## 4. الماكرو والمكونات القياسية (Unified Templates Macros)

المصدر الموحد في [`src/nexuscrm/templates/macros/`](file:///home/mostafa_m7/Desktop/nexuscrm/src/nexuscrm/templates/macros):
1. `macros/ui.html`: شارات الحالة الشفافة (`status_badge`)، رؤوس الصفحات، حالات الفراغ، ونوافذ التأكيد.
2. `macros/avatar.html`: ماكرو `render_avatar(user, size='md')` و`user_silhouette` — يعرض صورة المستخدم (`avatar_url`) إن وُجدت، وإلا أيقونة ظل متجهة (**Pure Silhouette SVG**؛ ممنوع أفتار الحروف المطبوعة لضمان التوحيد البصري وتجاوز تدقيق الـ QA).
3. `macros/bidi.html`: تنسيق الأرقام والعملات والهواتف داخل `<bdi dir="ltr">` بـ `font-mono tabular-nums`.
4. `macros/icons.html`: مكتبة الأيقونات المتجهة الموحدة.
5. `macros/pagination.html`: ترقيم الصفحات مع الحفاظ على معاملات الفلترة النشطة.

---

## 5. قاعدة النماذج السريعة والاختصارات (Ergonomics)

- **النماذج السريعة (3-Field Quick Add):** الحقول الأساسية الحرجة أولاً في الشاشة الأولى، والحقول الاختيارية داخل `<details>` قابل للطي.
- **اختصارات لوحة المفاتيح:** `Ctrl + K` / `Cmd + K` يفتح نافذة البحث النصي السريع الفوري (مع رابط اختياري للبحث الدلالي بالمعنى داخل النافذة)، و`Escape` يغلق الأدراج والنوافذ المنبثقة.

---

## 6. سياسة الأيقونات والثوابت الهندسية (Invariants)

1. **Pure SVG vs Emoji:** يُمنع استخدام الإيموجي النصية في الأزرار والقوائم والجداول والنوافذ (Pure SVG حصراً). يُسمح بالإيموجي المعبرة فقط داخل محتوى محادثة AI Copilot أو شارات الاحتفال الداخلية (`Zero Inbox` / `Won`).
2. **0 Inline Scripts / 0 HTML in Python:** جميع أكواد JS في `src/nexuscrm/static/js/`، وكل HTML عبر Jinja2.
3. **حماية النقر المزدوج وحفظ المدخلات:** `hx-disabled-elt="this"` على أزرار الإرسال، وعدم مسح حقول النموذج عند أخطاء `400`/`422`/`409`.
4. **حصانة الحالات النهائية (Terminal States):** يُحظر تماماً عرض شارات الخطر/التأخير/الركود الحمراء على السجلات المنتهية (`won`, `lost`, `resolved`, `closed`).
