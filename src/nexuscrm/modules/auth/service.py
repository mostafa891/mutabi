import hashlib
import logging
import secrets
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.exceptions import (
    InactiveUserError,
    InvalidCredentialsError,
    NexusCRMException,
)
from nexuscrm.core.security import hash_password, verify_password
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.auth.repository import UserRepository, user_repository
from nexuscrm.modules.auth.schemas import UserCreate

logger = logging.getLogger(__name__)

# هاش وهمي يُستخدم لموازنة زمن التحقق عند عدم وجود البريد الإلكتروني (منع Timing Oracle)
_DUMMY_PASSWORD_HASH = hash_password("nexuscrm-dummy-timing-guard")

PASSWORD_RESET_PREFIX = "password_reset:"
PASSWORD_RESET_TTL_SECONDS = 900


class UserAlreadyExistsError(NexusCRMException):
    """Raised when attempting to register with an already-registered email address."""

    def __init__(self, email: str):
        super().__init__(f"البريد الإلكتروني '{email}' مسجل مسبقاً بالفعل في النظام")


class AuthService:
    """
    Authentication service layer.
    Encapsulates authentication business logic and validation rules,
    delegating all persistence operations to UserRepository.
    """

    def __init__(self, user_repo: UserRepository = user_repository):
        self.user_repo = user_repo

    async def authenticate_user(
        self,
        db: AsyncSession,
        email: str,
        password: str,
    ) -> User:
        """
        Authenticate user credentials and enforce security checks.
        1. Look up user via repository.
        2. Verify password using Argon2id.
        3. Ensure the account is active.
        """
        user = await self.user_repo.get_by_email(db, email)
        if not user:
            verify_password(password, _DUMMY_PASSWORD_HASH)
            logger.warning(f"محاولة دخول فاشلة: البريد غير موجود ({email})")
            raise InvalidCredentialsError()

        if not verify_password(password, user.hashed_password):
            logger.warning(f"محاولة دخول فاشلة: كلمة مرور خاطئة للمستخدم ({email})")
            raise InvalidCredentialsError()

        if not user.is_active:
            logger.warning(f"محاولة دخول لحساب معطل ({email})")
            raise InactiveUserError()

        logger.info(f"تم تسجيل الدخول بنجاح: user_id={user.id}, email={user.email}")
        return user

    async def register_user(
        self,
        db: AsyncSession,
        user_in: UserCreate,
    ) -> User:
        """
        Register a new user account:
        1. Verify the email is not already registered.
        2. Hash the password with Argon2id.
        3. Persist the user via repository.
        """
        if await self.user_repo.exists_by_email(db, user_in.email):
            raise UserAlreadyExistsError(user_in.email)

        hashed = hash_password(user_in.password)
        new_user = User(
            email=user_in.email.strip().lower(),
            hashed_password=hashed,
            full_name=user_in.full_name,
            role=user_in.role,
            is_active=user_in.is_active,
        )
        created_user = await self.user_repo.create(db, new_user)
        logger.info(
            f"تم تسجيل مستخدم جديد بنجاح: user_id={created_user.id}, email={created_user.email}"
        )
        return created_user

    async def issue_tokens(self, user: User) -> tuple[str, str]:
        """
        Issue an access/refresh token pair and store the refresh jti in Redis.
        Returns: (access_token, refresh_token).
        """
        from nexuscrm.core.security import create_access_token, create_refresh_token
        from nexuscrm.core.token_store import token_store

        access_token = create_access_token(
            subject=user.id,
            token_version=getattr(user, "token_version", 1),
        )
        refresh_token, jti = create_refresh_token(subject=user.id)

        await token_store.store_refresh_token(user_id=user.id, jti=jti)
        return access_token, refresh_token

    async def refresh_tokens(
        self,
        db: AsyncSession,
        refresh_token_str: str,
    ) -> tuple[str, str, User]:
        """
        Validate and rotate a refresh token:
        1. Decode the token and verify its signature and type.
        2. Confirm the jti is present and unrevoked in Redis.
        3. Verify the user exists and is active.
        4. Rotate by revoking the old jti and issuing a new token pair.
        """
        from nexuscrm.core.exceptions import AuthenticationError
        from nexuscrm.core.security import decode_refresh_token
        from nexuscrm.core.token_store import token_store

        payload = decode_refresh_token(refresh_token_str)
        if not payload:
            raise AuthenticationError("رمز التجديد غير صالح أو منتهي الصلاحية")

        user_id_str = payload.get("sub")
        jti = payload.get("jti")
        if not user_id_str or not jti:
            raise AuthenticationError("بيانات رمز التجديد غير مكتملة")

        try:
            user_id = int(user_id_str)
        except ValueError:
            raise AuthenticationError("معرف المستخدم في الرمز غير صالح")

        # التحقق من أن الـ jti موجود ونشط في Redis
        is_valid = await token_store.is_refresh_token_valid(user_id, jti)
        if not is_valid:
            logger.warning(
                f"محاولة استخدام رمز تجديد ملغى أو غير مسجل: user_id={user_id}, jti={jti}"
            )
            raise AuthenticationError("تم إبطال رمز التجديد هذا مسبقاً")

        user = await self.user_repo.get_by_id(db, user_id)
        if not user or not user.is_active:
            await token_store.revoke_refresh_token(user_id, jti)
            raise InactiveUserError()

        # تدوير التوكن: إلغاء القديم فوراً
        await token_store.revoke_refresh_token(user_id, jti)

        # إصدار زوج توكنات جديد
        new_access, new_refresh = await self.issue_tokens(user)
        return new_access, new_refresh, user

    async def logout_user(
        self,
        user_id: int | str,
        refresh_token_str: str | None = None,
    ) -> None:
        """Sign out and immediately revoke the refresh token from Redis."""
        from nexuscrm.core.security import decode_refresh_token
        from nexuscrm.core.token_store import token_store

        if refresh_token_str:
            payload = decode_refresh_token(refresh_token_str)
            if payload and payload.get("jti"):
                await token_store.revoke_refresh_token(user_id, payload["jti"])
                return

        # في حال لم يتوفر الرمز أو للمزيد من الأمان، إلغاء كافة جلسات المستخدم
        await token_store.revoke_all_user_tokens(user_id)

    async def list_users(
        self,
        db: AsyncSession,
        limit: int = 100,
        skip: int = 0,
    ) -> Sequence[User]:
        """Return a paginated list of users registered in the system."""
        return await self.user_repo.list_all(db, limit=limit, skip=skip)

    async def update_profile(
        self,
        db: AsyncSession,
        user_id: int,
        full_name: str | None = None,
        phone: str | None = None,
        timezone: str | None = None,
        telegram_chat_id: str | None = None,
    ) -> User:
        """Update profile fields (full name, phone, timezone, Telegram chat ID) for the current user."""
        user = await self.user_repo.get_by_id(db, user_id)
        if not user:
            raise NexusCRMException("المستخدم غير موجود في النظام")
        if full_name is not None:
            user.full_name = full_name.strip() if full_name and full_name.strip() else None
        if phone is not None:
            user.phone = phone.strip() if phone and phone.strip() else None
        if timezone is not None:
            user.timezone = timezone.strip() if timezone and timezone.strip() else "Africa/Cairo"
        if telegram_chat_id is not None:
            user.telegram_chat_id = (
                telegram_chat_id.strip() if telegram_chat_id and telegram_chat_id.strip() else None
            )
        return await self.user_repo.update(db, user)

    async def change_password(
        self,
        db: AsyncSession,
        user_id: int,
        current_password: str,
        new_password: str,
        confirm_password: str,
    ) -> User:
        """Change the user's password after verification and bump token_version to revoke other sessions."""
        if new_password != confirm_password:
            raise NexusCRMException("كلمة المرور الجديدة وتأكيدها غير متطابقين")

        if len(new_password) < 8:
            raise NexusCRMException("يجب ألا تقل كلمة المرور الجديدة عن 8 أحرف")

        user = await self.user_repo.get_by_id(db, user_id)
        if not user:
            raise NexusCRMException("المستخدم غير موجود في النظام")

        if not verify_password(current_password, user.hashed_password):
            raise NexusCRMException("كلمة المرور الحالية غير صحيحة")

        if verify_password(new_password, user.hashed_password):
            raise NexusCRMException("لا يمكن اختيار كلمة مرور مطابقة لكلمة المرور الحالية")

        user.hashed_password = hash_password(new_password)
        user.token_version = (getattr(user, "token_version", 1) or 1) + 1
        updated = await self.user_repo.update(db, user)

        from nexuscrm.core.token_store import token_store

        await token_store.revoke_all_user_tokens(user.id)
        return updated

    async def get_user_workload_summary(self, db: AsyncSession, user_id: int) -> dict:
        """Fetch an async workload summary of deals, tickets, and contacts assigned to a staff member."""
        user = await self.user_repo.get_by_id(db, user_id)
        if not user:
            return {
                "deals": [],
                "tickets": [],
                "contacts": [],
                "deals_count": 0,
                "tickets_count": 0,
                "contacts_count": 0,
                "total_tasks": 0,
                "workload_level": "low",
            }

        from sqlalchemy import select

        from nexuscrm.modules.contacts.models import Contact
        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket

        deals_stmt = (
            select(Deal)
            .where(
                Deal.assigned_to_user_id == user_id,
                Deal.deleted_at.is_(None),
                Deal.is_deleted.is_(False),
            )
            .order_by(Deal.created_at.desc())
        )
        deals = (await db.execute(deals_stmt)).scalars().all()

        tickets_stmt = (
            select(Ticket)
            .where(
                Ticket.assigned_to_user_id == user_id,
                Ticket.deleted_at.is_(None),
                Ticket.is_deleted.is_(False),
            )
            .order_by(Ticket.created_at.desc())
        )
        tickets = (await db.execute(tickets_stmt)).scalars().all()

        contacts_stmt = (
            select(Contact)
            .where(
                Contact.owner_id == user_id,
                Contact.deleted_at.is_(None),
                Contact.is_deleted.is_(False),
            )
            .order_by(Contact.created_at.desc())
        )
        contacts = (await db.execute(contacts_stmt)).scalars().all()

        total_tasks = len(deals) + len(tickets)
        workload_level = "high" if total_tasks > 15 else ("medium" if total_tasks > 7 else "low")

        return {
            "deals": list(deals),
            "tickets": list(tickets),
            "contacts": list(contacts),
            "deals_count": len(deals),
            "tickets_count": len(tickets),
            "contacts_count": len(contacts),
            "total_tasks": total_tasks,
            "workload_level": workload_level,
        }

    async def initiate_2fa_setup(self, db: AsyncSession, user_id: int) -> dict:
        """Generate a 2FA secret and QR code and store the pending secret on the user."""
        from nexuscrm.modules.auth.totp_service import two_factor_service

        user = await self.user_repo.get_by_id(db, user_id)
        if not user:
            raise NexusCRMException("المستخدم غير موجود في النظام")
        if user.is_2fa_enabled:
            raise NexusCRMException(
                "المصادقة الثنائية مفعلة بالفعل لهذا الحساب. يرجى تعطيلها أولاً قبل إعادة التهيئة."
            )

        data = two_factor_service.generate_setup_data(user.email)
        user.totp_secret = data["secret"]
        await self.user_repo.update(db, user)

        return {
            "secret": data["secret"],
            "qr_svg": data["qr_svg"],
            "uri": data["uri"],
        }

    async def confirm_2fa_setup(self, db: AsyncSession, user_id: int, code: str) -> list[str]:
        """Verify the 6-digit TOTP code to finalize 2FA activation and generate backup codes."""
        from nexuscrm.modules.auth.totp_service import two_factor_service

        user = await self.user_repo.get_by_id(db, user_id)
        if not user or not user.totp_secret:
            raise NexusCRMException("لم يتم تهيئة المفتاح السري للمصادقة الثنائية")

        if not await two_factor_service.verify_code_and_consume(
            user.totp_secret, code, user_id=user.id
        ):
            raise NexusCRMException("رمز التحقق غير صحيح، يرجى كتابة الرمز المكون من 6 أرقام بدقة")

        backup_codes = two_factor_service.generate_backup_codes(8)
        user.is_2fa_enabled = True
        user.backup_codes = backup_codes
        await self.user_repo.update(db, user)
        return backup_codes

    async def disable_2fa(self, db: AsyncSession, user_id: int, current_password: str) -> bool:
        """Disable 2FA after verifying the user's current password."""
        user = await self.user_repo.get_by_id(db, user_id)
        if not user:
            raise NexusCRMException("المستخدم غير موجود في النظام")

        if not verify_password(current_password, user.hashed_password):
            raise NexusCRMException("كلمة المرور الحالية غير صحيحة")

        user.is_2fa_enabled = False
        user.totp_secret = None
        user.backup_codes = []
        await self.user_repo.update(db, user)
        return True

    async def regenerate_backup_codes(self, db: AsyncSession, user_id: int) -> list[str]:
        """Generate new backup codes for the user, replacing any existing ones."""
        from nexuscrm.modules.auth.totp_service import two_factor_service

        user = await self.user_repo.get_by_id(db, user_id)
        if not user or not user.is_2fa_enabled:
            raise NexusCRMException("المصادقة الثنائية غير مفعلة لهذا الحساب")

        backup_codes = two_factor_service.generate_backup_codes(8)
        user.backup_codes = backup_codes
        await self.user_repo.update(db, user)
        return backup_codes

    async def verify_2fa_login(
        self,
        db: AsyncSession,
        user_id: int,
        code: str,
    ) -> tuple[User, bool]:
        """
        Verify a 2FA TOTP code or backup recovery code during login.
        Returns (user, used_backup_code).
        """
        from nexuscrm.modules.auth.totp_service import two_factor_service

        user = await self.user_repo.get_by_id_for_update(db, user_id, skip_locked=False)
        if not user or not user.is_active or not user.is_2fa_enabled:
            raise InvalidCredentialsError()

        # 1. فحص كود الـ TOTP المكون من 6 أرقام أولاً مع حماية إعادة الاستخدام (Replay Protection)
        if await two_factor_service.verify_code_and_consume(
            user.totp_secret, code, user_id=user.id
        ):
            return user, False

        # 2. فحص ما إذا كان كود طوارئ احتياطي
        matched, updated_codes = two_factor_service.verify_and_consume_backup_code(
            user.backup_codes, code
        )
        if matched:
            user.backup_codes = updated_codes
            await self.user_repo.update(db, user)
            return user, True

        raise InvalidCredentialsError("رمز التحقق أو كود الطوارئ غير صحيح")

    async def request_password_reset(
        self,
        db: AsyncSession,
        email: str,
        base_url: str,
    ) -> bool:
        """
        Create a secure single-use password reset token in Redis and dispatch its email link.
        Prevents user enumeration by avoiding disclosure of whether the account exists.
        """
        from nexuscrm.core.mailer import mailer_service
        from nexuscrm.core.token_store import get_redis_client
        from nexuscrm.modules.audit.service import audit_service

        clean_email = (email or "").strip().lower()
        if not clean_email or "@" not in clean_email:
            return False

        user = await self.user_repo.get_by_email(db, clean_email)
        if not user or not user.is_active:
            return False

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        redis_client = get_redis_client()
        await redis_client.set(
            f"{PASSWORD_RESET_PREFIX}{token_hash}",
            str(user.id),
            ex=PASSWORD_RESET_TTL_SECONDS,
        )

        reset_url = f"{base_url.rstrip('/')}/auth/reset-password?token={raw_token}"
        plain_body = (
            f"مرحباً {user.full_name or user.email}،\n\n"
            "تم استلام طلب لإعادة تعيين كلمة المرور لحسابك في مُتابِع.\n"
            f"استخدم الرابط التالي (صالح لمدة 15 دقيقة ولمرة واحدة فقط):\n{reset_url}\n\n"
            "إذا لم تطلب ذلك، يمكنك تجاهل هذه الرسالة بأمان."
        )
        await mailer_service.send_email(
            to_email=user.email,
            subject="استعادة كلمة المرور — مُتابِع",
            plain_body=plain_body,
            context={"reset_url": reset_url, "user_name": user.full_name or user.email},
        )
        await audit_service.log_event(
            db=db,
            action="PASSWORD_RESET_REQUESTED",
            entity_type="user",
            entity_id=user.id,
            actor=user,
            summary=f"طلب استعادة كلمة المرور للحساب {user.email}",
        )
        await db.commit()
        return True

    async def verify_password_reset_token(self, token: str) -> int | None:
        """Validate a password reset token without consuming it (fails closed if Redis is unavailable)."""
        from nexuscrm.core.token_store import get_redis_client

        clean_token = (token or "").strip()
        if len(clean_token) < 20:
            return None

        token_hash = hashlib.sha256(clean_token.encode("utf-8")).hexdigest()
        try:
            raw_uid = await get_redis_client().get(f"{PASSWORD_RESET_PREFIX}{token_hash}")
        except Exception as exc:
            logger.warning("فشل التحقق من رمز استعادة كلمة المرور عبر Redis: %s", exc)
            return None

        if not raw_uid:
            return None
        try:
            uid_str = raw_uid.decode("utf-8") if isinstance(raw_uid, bytes) else str(raw_uid)
            return int(uid_str)
        except ValueError:
            return None

    async def complete_password_reset(
        self,
        db: AsyncSession,
        token: str,
        new_password: str,
        confirm_password: str,
    ) -> User:
        """Atomically consume the reset token, update the password, and revoke all active sessions."""
        from nexuscrm.core.token_store import get_redis_client, token_store
        from nexuscrm.modules.audit.service import audit_service

        if new_password != confirm_password:
            raise NexusCRMException("كلمة المرور الجديدة وتأكيدها غير متطابقين")

        if len(new_password) < 8:
            raise NexusCRMException("يجب ألا تقل كلمة المرور الجديدة عن 8 أحرف")

        clean_token = (token or "").strip()
        if len(clean_token) < 20:
            raise NexusCRMException("رابط استعادة كلمة المرور غير صالح أو منتهي الصلاحية.")

        token_hash = hashlib.sha256(clean_token.encode("utf-8")).hexdigest()
        try:
            raw_uid = await get_redis_client().getdel(f"{PASSWORD_RESET_PREFIX}{token_hash}")
        except Exception as exc:
            logger.error("تعذر استهلاك رمز استعادة كلمة المرور من Redis (Fail-Closed): %s", exc)
            raise NexusCRMException("تعذر التحقق من رابط الاستعادة حالياً، يرجى المحاولة لاحقاً.")

        if not raw_uid:
            raise NexusCRMException("رابط استعادة كلمة المرور غير صالح أو منتهي الصلاحية.")

        try:
            user_id = int(raw_uid.decode("utf-8") if isinstance(raw_uid, bytes) else str(raw_uid))
        except ValueError:
            raise NexusCRMException("رابط استعادة كلمة المرور غير صالح أو منتهي الصلاحية.")

        user = await self.user_repo.get_by_id(db, user_id)
        if not user or not user.is_active:
            raise NexusCRMException("الحساب غير نشط أو غير موجود.")

        user.hashed_password = hash_password(new_password)
        user.token_version = (getattr(user, "token_version", 1) or 1) + 1
        updated = await self.user_repo.update(db, user)

        await token_store.revoke_all_user_tokens(user.id)
        await audit_service.log_event(
            db=db,
            action="PASSWORD_RESET_COMPLETED",
            entity_type="user",
            entity_id=user.id,
            actor=user,
            summary=f"تمت إعادة تعيين كلمة المرور وإبطال الجلسات للحساب {user.email}",
        )
        await db.commit()
        return updated


auth_service = AuthService()
