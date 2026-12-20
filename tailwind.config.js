// tailwind.config.js
module.exports = {
  content: [
    "./src/nexuscrm/templates/**/*.html",
    "./src/nexuscrm/static/**/*.js",
  ],
  theme: {
    extend: {
      fontFamily: {
        // خط IBM Plex Sans Arabic هو الأفضل تقنياً للأرقام والجداول العربية والإنجليزية معاً
        sans: ['"IBM Plex Sans Arabic"', '"Inter"', "sans-serif"],
        mono: ['"JetBrains Mono"', "monospace"], // للأكواد والـ IDs والـ JSON
      },
    },
  },
  daisyui: {
    themes: [
      {
        "nexus-light": {
          "primary": "#18181b",          // أسود كربوني فخم للأزرار الرئيسية
          "primary-content": "#ffffff",  // نص أبيض ناصع
          "secondary": "#d97706",        // كهرماني دافئ للتميز والـ VIP
          "secondary-content": "#ffffff",
          "accent": "#6d28d9",           // بنفسجي ياقوتي للذكاء الاصطناعي
          "accent-content": "#ffffff",
          "neutral": "#27272a",          // معدن داكن للقوائم والتولتيب
          "neutral-content": "#fafafa",
          "base-100": "#ffffff",         // سطح الجداول والبطاقات (أبيض نقي للتباين)
          "base-200": "#f1f2f4",         // خلفية الموقع (سلفر بلاتيني فاتح مريح للعين)
          "base-300": "#dcdfe4",         // حدود فضية دقيقة واضحة
          "base-content": "#09090b",     // نص حاد وواضح جداً
          "info": "#2563eb",
          "success": "#047857",          // أخضر زمردي داكن وفخم (Emerald)
          "warning": "#b45309",          // كهرماني دافئ
          "error": "#be123c",            // أحمر ياقوتي (Rose/Ruby) بدلاً من الفاقع

          "--rounded-box": "0.875rem",   // 14px حواف هندسية ناعمة
          "--rounded-btn": "0.625rem",   // 10px للأزرار والمدخلات
          "--rounded-badge": "0.375rem", // 6px للشارات
          "--animation-btn": "0.18s",    // استجابة ناعمة للأزرار
          "--btn-focus-scale": "0.99",
          "--border-btn": "1px",
          "--tab-border": "1px",
          "--tab-radius": "0.5rem",
        },
        "nexus-dark": {
          "primary": "#f4f4f5",          // زر سلفر بلاتيني مضيء في الوضع المظلم!
          "primary-content": "#09090b",  // نص أسود حاد داخل الزر الفضي
          "secondary": "#f59e0b",        // ذهبي شامبين دافئ
          "secondary-content": "#09090b",
          "accent": "#a78bfa",           // بنفسجي متوهج للـ AI
          "accent-content": "#09090b",
          "neutral": "#27272a",
          "neutral-content": "#f4f4f5",
          "base-100": "#121316",         // سلفر غامق جداً (Gunmetal) للبطاقات والجداول
          "base-200": "#09090b",         // خلفية الشاشة العميقة (Obsidian)
          "base-300": "#27272a",         // حواف تيتانيوم معدنية دقيقة
          "base-content": "#f4f4f5",     // نص فضي فاتح مريح للعين
          "info": "#38bdf8",
          "success": "#10b981",          // زمردي مضيء
          "warning": "#fbbf24",          // شامبين ذهبي
          "error": "#f43f5e",            // ياقوتي متوهج

          "--rounded-box": "0.875rem",
          "--rounded-btn": "0.625rem",
          "--rounded-badge": "0.375rem",
          "--animation-btn": "0.18s",
          "--btn-focus-scale": "0.99",
          "--border-btn": "1px",
          "--tab-border": "1px",
          "--tab-radius": "0.5rem",
        },
      },
    ],
  },
  plugins: [
    require("daisyui"),
  ],
};
