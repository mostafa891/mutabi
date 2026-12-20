import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

# استيراد إعدادات المشروع وموديلات Base
from nexuscrm.core.config import settings
from nexuscrm.core.database import Base
import nexuscrm.modules.audit.models  # noqa: F401
import nexuscrm.modules.auth.models  # noqa: F401
import nexuscrm.modules.contacts.models  # noqa: F401
import nexuscrm.modules.interactions.models  # noqa: F401
import nexuscrm.modules.pipeline.models  # noqa: F401
import nexuscrm.modules.tickets.models  # noqa: F401
import nexuscrm.modules.workflows.models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# مراقبة الجداول
target_metadata = Base.metadata

# تعيين الرابط الرئيسي
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)


def run_migrations_offline() -> None:
    """تشغيل الترحيل في وضع Offline بدون اتصال بالإنترنت."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """تشغيل الترحيل بنمط Async باستخدام محرك الاتصال بقاعدة البيانات."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = settings.DATABASE_URL

    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """تشغيل الترحيل في وضع Online."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
