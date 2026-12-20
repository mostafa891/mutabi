import argparse
import asyncio

from nexuscrm.core.database import async_session_factory
from nexuscrm.core.security import hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.repository import user_repository


async def create_or_update_admin(
    email: str, password: str, full_name: str, role: str = "root"
) -> None:
    """إنشاء أو تحديث حساب المالك الأساسي (Root) أو مدير النظام (Admin)."""
    target_role = UserRole.ROOT if role == "root" else UserRole.ADMIN

    async with async_session_factory() as session:
        user = await user_repository.get_by_email(session, email)

        if user:
            print(
                f"المستخدم {email} موجود بالفعل. جاري تحديث كلمة المرور وصلاحية {target_role.value}..."
            )
            user.hashed_password = hash_password(password)
            user.role = target_role
            user.is_active = True
            user.full_name = full_name
        else:
            print(f"جاري إنشاء حساب جذر/مدير جديد: {email}...")
            user = User(
                email=email.strip().lower(),
                hashed_password=hash_password(password),
                full_name=full_name,
                role=target_role,
                is_active=True,
            )
            session.add(user)

        await session.commit()
        print("=" * 50)
        print(f" تم إنشاء / تحديث الحساب بنجاح ({target_role.value})!")
        print(f"البريد الإلكتروني : {email}")
        print(f"كلمة المرور       : {password}")
        print(f"الدور (Role)      : {target_role.value}")
        print("=" * 50)


def main():
    parser = argparse.ArgumentParser(description="إنشاء أول حساب مالك لنظام NexusCRM")
    parser.add_argument("--email", default="admin@nexuscrm.com", help="بريد المالك / المدير")
    parser.add_argument("--password", default="admin123456", help="كلمة المرور")
    parser.add_argument("--name", default="مالك النظام (Root)", help="الاسم الكامل")
    parser.add_argument(
        "--role", default="root", choices=["root", "admin"], help="الدور: root أو admin"
    )

    args = parser.parse_args()
    asyncio.run(create_or_update_admin(args.email, args.password, args.name, args.role))


if __name__ == "__main__":
    main()
