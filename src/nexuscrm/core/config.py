import logging
import os
import secrets
from functools import lru_cache
from typing import Literal

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# قائمة المفاتيح التجريبية غير الآمنة المحظورة قطعياً في بيئة الإنتاج
INSECURE_DEFAULT_KEYS = {
    "nexuscrm-super-secret-key-for-development-only-change-in-prod",
    "nexus_whsec_change_in_production",
    "secret",
    "changeme",
    "admin",
    "password",
    "12345678",
}


class Settings(BaseSettings):
    PROJECT_NAME: str = "Mutabi"
    VERSION: str = "0.1.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: Literal["development", "staging", "production", "testing"] = "development"
    DEBUG: bool = False

    # العملة الافتراضية للنظام (قابلة للضبط عبر متغير البيئة DEFAULT_CURRENCY)
    DEFAULT_CURRENCY: str = "USD"

    # هوية الشركة وضريبة القيمة المضافة الافتراضية لعروض الأسعار
    COMPANY_NAME: str = "Mutabi"
    COMPANY_SUBTITLE: str = "Enterprise CRM & Operations Platform"
    COMPANY_REGISTRATION_NUMBER: str = ""
    COMPANY_TAX_ID: str = ""
    DEFAULT_VAT_RATE: float = 15.0

    # وضع العرض التوضيحي: إخفاء الوحدات المتقدمة (المسارات، التحليلات، التقويم، Copilot)
    DEMO_HIDE_ADVANCED_NAV: bool = False

    # رابط اتصال PostgreSQL غير المتزامن
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgrespassword@localhost:5433/nexuscrm"

    # رابط اتصال خادم التخزين المؤقت وطابور المهام Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # رابط خدمة المتجهات اللغوية المعزولة (اختياري، إن لم يوجد يعمل محلياً)
    AI_SERVICE_URL: str | None = None

    # إعدادات حوض الاتصالات (Connection Pool)
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_PRE_PING: bool = True

    # إعدادات التوقيت وأيام العمل الرسمية للمؤسسة (SLA & Business Hours)
    APP_TIMEZONE: str = "Africa/Cairo"
    APP_WORK_DAYS: str = "6,0,1,2,3"  # الأحد (6) إلى الخميس (3)
    APP_WORK_START_HOUR: int = 9
    APP_WORK_END_HOUR: int = 17

    # إعدادات الأمان والمصادقة (JWT & Security)
    # توليد مفتاح سري عشوائي مشفر تلقائياً (64 حرفاً سداسي عشري = 256 بت) عند عدم تعيينه في .env
    SECRET_KEY: str = Field(default_factory=lambda: secrets.token_hex(32))
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15  # 15 دقيقة لرمز الوصول القصير
    COOKIE_NAME: str = "access_token"
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7  # 7 أيام لرمز التجديد
    REFRESH_COOKIE_NAME: str = "refresh_token"

    # إعدادات حماية الكوكيز وملفات تعريف الارتباط
    SECURE_COOKIES: bool = False  # تُفعل تلقائياً كـ True في الإنتاج عبر HTTPS
    COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    COOKIE_HTTPONLY: bool = True

    # نطاقات CORS المسموح بها (محددة صراحة لدعم الكوكيز والجلسات بأمان ومنع الاختراق عبر النطاقات)
    CORS_ORIGINS: list[str] = [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

    # إعدادات التوليد التلقائي لمدير النظام عند أول إقلاع (Auto-Provisioning)
    INITIAL_ADMIN_EMAIL: str | None = None
    INITIAL_ADMIN_PASSWORD: str | None = None
    INITIAL_ADMIN_NAME: str = "مدير النظام"

    # إعدادات خادم البريد الحقيقي (SMTP Mailer)
    SMTP_ENABLED: bool = False
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = "noreply@mutabi.app"
    SMTP_FROM_NAME: str = "Mutabi Support"
    SMTP_USE_TLS: bool = True

    # إعدادات بوابة WhatsApp (Meta Cloud API / WAHA / Evolution API)
    WHATSAPP_ENABLED: bool = False
    WHATSAPP_API_URL: str = "http://waha:3000/api/sendText"
    WHATSAPP_API_TOKEN: str = ""
    WHATSAPP_SESSION: str = "default"

    # إعدادات إشعارات تيليجرام (Telegram Notifications & Action)
    TELEGRAM_ENABLED: bool = False
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_DEFAULT_CHAT_ID: str = ""

    # إعدادات الذكاء الاصطناعي للاستخراج متعدد الوسائط ومساعد Copilot (Google Gemini via LiteLLM)
    LLM_MODEL: str = "gemini/gemini-2.5-flash"
    LLM_API_KEY: str | None = None
    GEMINI_API_KEY: str | None = None
    LLM_API_BASE: str | None = (
        None  # مخصص لنماذج الاستضافة المحلية (مثل Ollama: http://localhost:11434)
    )

    # مفتاح توقيع الـ Outbound Webhooks (HMAC-SHA256)
    # توليد مفتاح توقيع مشفر عشوائياً تلقائياً عند عدم تعيينه في .env
    WEBHOOK_SIGNING_SECRET: str = Field(default_factory=lambda: secrets.token_hex(32))

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def normalize_database_url(cls, v: str | None) -> str:
        """
        Normalize cloud PostgreSQL connection URLs (Railway / Heroku / Supabase / Render)
        by converting bare `postgres://` and `postgresql://` schemes to `postgresql+asyncpg://`.
        """
        if not v or not isinstance(v, str):
            return "postgresql+asyncpg://postgres:postgrespassword@localhost:5433/nexuscrm"
        url = v.strip()
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://") and not url.startswith("postgresql+"):
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]
        return url

    @field_validator("SECRET_KEY", mode="before")
    @classmethod
    def validate_or_generate_secret_key(cls, v: str | None) -> str:
        """
        Validate `SECRET_KEY` strength and reject exposed/default keys in production:
        - Generates a 256-bit random key via `secrets.token_hex` when omitted in non-production.
        - Fails startup in production if the key is empty, weak, or matches an insecure default.
        """
        env = os.getenv("ENVIRONMENT", "development").lower()
        if not v or not str(v).strip() or str(v).strip() in INSECURE_DEFAULT_KEYS:
            if env == "production":
                raise ValueError(
                    "Security error: cannot run in production with a default or empty SECRET_KEY. "
                    "Generate a strong key via 'openssl rand -hex 32' and set it in .env."
                )
            generated = secrets.token_hex(32)
            logger.warning(
                "No custom SECRET_KEY configured; generated an ephemeral 256-bit key: %s...",
                generated[:12],
            )
            return generated
        return str(v).strip()

    @field_validator("WEBHOOK_SIGNING_SECRET", mode="before")
    @classmethod
    def validate_or_generate_webhook_secret(cls, v: str | None) -> str:
        """
        Validate `WEBHOOK_SIGNING_SECRET` strength and generate a 256-bit fallback when absent:
        - Rejects exposed/default keys in production.
        - Generates a random 256-bit secret automatically in development and test environments.
        """
        env = os.getenv("ENVIRONMENT", "development").lower()
        if not v or not str(v).strip() or str(v).strip() in INSECURE_DEFAULT_KEYS:
            if env == "production":
                raise ValueError(
                    "Security error: cannot run webhooks in production with a default or empty WEBHOOK_SIGNING_SECRET. "
                    "Set a strong WEBHOOK_SIGNING_SECRET in .env."
                )
            generated = secrets.token_hex(32)
            logger.info("تم توليد مفتاح توقيع Webhooks مشفر عشوائياً تلقائياً.")
            return generated
        return str(v).strip()

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Load and cache application settings once in memory."""
    return Settings()


settings = get_settings()
