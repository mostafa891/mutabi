"""Nexus AI Service for multimodal CRM data extraction.

Provides text and audio entity extraction with graceful heuristic fallback.
"""

import base64
import logging
import re
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.event_bus import event_bus
from nexuscrm.core.events import CustomerEvent, EventTypes
from nexuscrm.modules.ai.prompts import NEXUS_ENTITY_EXTRACTION_PROMPT
from nexuscrm.modules.ai.schemas import AIReviewCommitRequest, ExtractedCRMDataSchema
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.contacts.repository import contact_repository
from nexuscrm.modules.contacts.schemas import normalize_phone_e164
from nexuscrm.modules.interactions.models import Interaction, InteractionChannel
from nexuscrm.modules.pipeline.models import Deal

logger = logging.getLogger(__name__)


class NexusAIService:
    """Multimodal AI extraction engine for NexusCRM."""

    @classmethod
    async def extract_crm_data_multimodal(
        cls,
        text_content: str | None = None,
        audio_bytes: bytes | None = None,
        audio_mime: str = "audio/mp3",
        model: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> ExtractedCRMDataSchema:
        """
        Extract contact, deal, and sentiment data using any LiteLLM-supported model
        (OpenAI, Anthropic, Gemini, Groq, Ollama / vLLM):
        - Accepts text or an audio payload for multimodal models.
        - Extracts a clean JSON object validated against the Pydantic schema.
        - Falls back gracefully to the local heuristic extractor on connection or key errors.
        """
        clean_text = (text_content or "").strip()

        raw_model = model or settings.LLM_MODEL or "gemini/gemini-2.5-flash"
        target_model = str(raw_model).strip()
        target_api_key = (
            api_key
            or settings.LLM_API_KEY
            or getattr(settings, "GEMINI_API_KEY", None)
            or "dummy-local-key"
        )
        target_api_base = api_base or settings.LLM_API_BASE or None
        has_llm_config = bool(
            settings.LLM_API_KEY
            or getattr(settings, "GEMINI_API_KEY", None)
            or api_key
            or settings.LLM_API_BASE
            or api_base
        )

        if has_llm_config:
            try:
                import litellm

                system_instruction = NEXUS_ENTITY_EXTRACTION_PROMPT

                user_content: list[dict[str, Any]] = []
                if audio_bytes:
                    b64_audio = base64.b64encode(audio_bytes).decode("utf-8")
                    raw_sub = audio_mime.split(";")[0].strip().lower().split("/")[-1]
                    mime_map = {
                        "mpeg": "mp3",
                        "mp3": "mp3",
                        "x-wav": "wav",
                        "wav": "wav",
                        "wave": "wav",
                        "mp4": "m4a",
                        "x-m4a": "m4a",
                        "m4a": "m4a",
                        "aac": "aac",
                        "ogg": "ogg",
                        "webm": "webm",
                        "flac": "flac",
                    }
                    fmt = mime_map.get(raw_sub, "mp3")
                    user_content.append(
                        {
                            "type": "input_audio",
                            "input_audio": {"data": b64_audio, "format": fmt},
                        }
                    )
                    audio_prompt = "حلل هذه المكالمة الصوتية واستخرج بيانات الـ CRM كـ JSON."
                    if clean_text:
                        audio_prompt += f"\n\nملاحظات نصية إضافية مرفقة:\n{clean_text}"
                    user_content.append({"type": "text", "text": audio_prompt})
                else:
                    user_content.append({"type": "text", "text": clean_text})

                messages = [
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": user_content},
                ]

                # محاولة الاستدعاء مع وضع الـ JSON العام ومهلة صارمة
                try:
                    resp = await litellm.acompletion(
                        model=target_model,
                        messages=messages,
                        response_format={"type": "json_object"},
                        api_key=target_api_key,
                        api_base=target_api_base,
                        temperature=0.1,
                        timeout=15,
                        num_retries=0,
                    )
                except Exception as first_err:
                    err_low = str(first_err).lower()
                    if "response_format" in err_low or "json_object" in err_low:
                        # بعض الموديلات (مثل Anthropic أو المحلية) لا تقبل response_format، يعاد الطلب بدونها
                        resp = await litellm.acompletion(
                            model=target_model,
                            messages=messages,
                            api_key=target_api_key,
                            api_base=target_api_base,
                            temperature=0.1,
                            timeout=15,
                            num_retries=0,
                        )
                    else:
                        raise

                raw_content = resp.choices[0].message.content or ""
                return cls._normalize_and_validate_json(
                    raw_content, clean_text, had_audio=bool(audio_bytes)
                )
            except Exception as exc:
                logger.warning(
                    f"تعذر استدعاء LiteLLM API للنموذج ({target_model}): {exc}. يتم التراجع إلى المحلل الاستدلالي المدمج."
                )

        # التراجع الاستدلالي المدمج (Rule-based & Regex Fallback)
        return cls._fallback_heuristic_extractor(clean_text, had_audio=bool(audio_bytes))

    @classmethod
    def _normalize_and_validate_json(
        cls, raw_content: str, clean_text: str, had_audio: bool = False
    ) -> ExtractedCRMDataSchema:
        """
        Sanitize and extract a clean JSON object from LLM responses (OpenAI, Anthropic, Gemini, Groq, Ollama).
        Handles Markdown code fences (```json), surrounding prose, and minor formatting noise.
        """
        if not raw_content or not raw_content.strip():
            return cls._fallback_heuristic_extractor(clean_text, had_audio=had_audio)

        text = raw_content.strip()

        # 1. إزالة كتل الماركداون البرمجية ```json ... ```
        if "```" in text:
            code_block_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
            if code_block_match:
                text = code_block_match.group(1).strip()

        # 2. استخراج أول كتلة أقواس مجعدة { ... } في حال وجود نصوص سابقة أو لاحقة
        if not (text.startswith("{") and text.endswith("}")):
            brace_match = re.search(r"(\{[\s\S]*\})", text)
            if brace_match:
                text = brace_match.group(1).strip()

        try:
            import json

            parsed = json.loads(text)
            if isinstance(parsed, dict):
                extracted = ExtractedCRMDataSchema.model_validate(parsed)
                if not extracted.raw_text:
                    extracted.raw_text = clean_text or "محادثة معالجة بالذكاء الاصطناعي."
                extracted.extraction_source = "llm"
                extracted.audio_fallback_warning = None
                return extracted
        except Exception as parse_err:
            logger.warning(
                "فشل تحليل JSON من النموذج اللغوي (%s). جاري التحويل للمحلل الاستدلالي المدمج.",
                parse_err,
            )

        return cls._fallback_heuristic_extractor(clean_text, had_audio=had_audio)

    @classmethod
    def _fallback_heuristic_extractor(
        cls, text: str, had_audio: bool = False
    ) -> ExtractedCRMDataSchema:
        """
        Fast local heuristic extractor that parses core CRM fields without external API calls when no API key is configured.
        """
        audio_warning = None
        source = "heuristic_fallback"
        if had_audio and not text:
            audio_warning = (
                "تعذر تفريغ التسجيل الصوتي آلياً عبر المزود السحابي حالياً (نموذج غير متاح أو الكوتا منتهية)."
                " تم فتح الاستمارة للمراجعة وتدوين البيانات يدوياً."
            )
            source = "quota_exhausted_audio"

        # استخراج الهاتف (يدعم الأرقام السعودية 10 خانات والمصرية 11 خانة وصيغ E.164)
        phone_match = re.search(r"(?:\+?201[0125]\d{8}|01[0125]\d{8}|\+?9665\d{8}|05\d{8})", text)
        phone = phone_match.group(0) if phone_match else None

        # استخراج البريد
        email_match = re.search(r"[\w\.-]+@[\w\.-]+\.\w+", text)
        email = email_match.group(0) if email_match else None

        # استخراج المبالغ والعملة
        val_match = re.search(
            r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:ريال|sar|دولار|usd|جنيه|egp)", text, re.IGNORECASE
        )
        deal_value = Decimal("0.00")
        deal_currency = "SAR"
        if val_match:
            deal_value = Decimal(val_match.group(1).replace(",", ""))
            if "دولار" in val_match.group(0) or "usd" in val_match.group(0).lower():
                deal_currency = "USD"
            elif "جنيه" in val_match.group(0) or "egp" in val_match.group(0).lower():
                deal_currency = "EGP"

        # استخراج اسم مقترح
        name_match = re.search(
            r"(?:العميل|معي|الاستاذ|الأستاذ|م\.|مهندس|د\.|دكتور)\s+([^\n,،\.\-]+)", text
        )
        contact_name = name_match.group(1).strip() if name_match else "عميل جديد"
        if len(contact_name) > 50:
            contact_name = contact_name[:50].strip()

        # استخراج نبرة تقريبية
        sentiment = "neutral"
        lower_t = text.lower()
        if any(w in lower_t for w in ["ممتاز", "رائع", "موافق", "مهتم", "سعيد", "تمام"]):
            sentiment = "positive"
        elif any(w in lower_t for w in ["غالي", "متردد", "افكر", "أفكر", "صعب", "بنشوف"]):
            sentiment = "hesitant"
        elif any(w in lower_t for w in ["سيء", "مشكلة", "غاضب", "تأخير", "شكوى"]):
            sentiment = "angry"

        # الملخص
        if had_audio and not text:
            summary = "مكالمة مسجلة — يرجى تدوين الملاحظات هنا بعد الاستماع للتسجيل"
        else:
            summary = text[:200].strip() if text else "تفاعل جديد مسجل عبر الاستخراج الذكي"
            if len(text) > 200:
                summary += "..."

        return ExtractedCRMDataSchema(
            contact_name=contact_name,
            contact_phone=phone,
            contact_email=email,
            company_name=None,
            job_title=None,
            deal_title=f"صفقة محتملة — {contact_name}" if deal_value > 0 else None,
            deal_value=deal_value,
            deal_currency=deal_currency,
            suggested_stage="lead",
            customer_sentiment=sentiment,
            key_objections=[],
            interaction_summary=summary,
            raw_text=text or ("تسجيل صوتي للمكالمة" if had_audio else None),
            extraction_source=source,
            audio_fallback_warning=audio_warning,
        )

    @classmethod
    async def _upsert_review_contact(
        cls,
        db: AsyncSession,
        data: AIReviewCommitRequest,
        current_user_id: int | None,
        stage_enum: ContactStage,
        current_user_role: UserRole | None = None,
    ) -> tuple[Contact, bool]:
        contact = None
        clean_email = data.contact_email.strip().lower() if data.contact_email else None
        clean_phone = normalize_phone_e164(data.contact_phone)

        if clean_email:
            contact = await contact_repository.get_by_email(db, clean_email)
        if not contact and clean_phone:
            contact = await contact_repository.get_by_phone(db, clean_phone)

        if contact:
            if (
                contact.owner_id is not None
                and current_user_id is not None
                and contact.owner_id != current_user_id
                and current_user_role not in (UserRole.ADMIN, UserRole.ROOT)
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="لا تملك صلاحية تعديل بيانات عميل مملوك لمندوب آخر.",
                )
            if not contact.company and data.company_name:
                contact.company = data.company_name
            if not contact.job_title and data.job_title:
                contact.job_title = data.job_title
            return contact, False

        new_contact = Contact(
            name=data.contact_name,
            email=clean_email,
            phone=clean_phone or data.contact_phone,
            company=data.company_name,
            job_title=data.job_title,
            stage=stage_enum,
            source=ContactSource.MANUAL,
            owner_id=current_user_id,
        )
        db.add(new_contact)
        await db.flush()
        return new_contact, True

    @classmethod
    async def _enqueue_review_embeddings(
        cls, contact_id: int, interaction_id: int, deal_id: int | None
    ) -> None:
        try:
            from nexuscrm.workers.queue import get_arq_pool

            pool = await get_arq_pool()
            if pool:
                await pool.enqueue_job("generate_contact_embedding_task", contact_id)
                await pool.enqueue_job("generate_interaction_embedding_task", interaction_id)
                if deal_id:
                    await pool.enqueue_job("generate_deal_embedding_task", deal_id)
        except Exception as e:
            logger.warning(f"تعذر إدراج مهمة توليد المتجه الدلالي في ARQ: {e}")

    @classmethod
    async def commit_reviewed_data(
        cls,
        db: AsyncSession,
        data: AIReviewCommitRequest,
        current_user_id: int | None = None,
    ) -> dict[str, Any]:
        """
        Atomically persist human-reviewed contact, deal, and interaction records to the database.
        """
        try:
            stage_enum = ContactStage(data.stage)
        except ValueError:
            stage_enum = ContactStage.LEAD

        actor = await db.get(User, current_user_id) if current_user_id else None
        actor_role = actor.role if actor else None

        # 1. البحث عن عميل مطابق أو إنشاء عميل جديد مع حارس ملكية المندوب
        contact, is_new_contact = await cls._upsert_review_contact(
            db, data, current_user_id, stage_enum, current_user_role=actor_role
        )

        # 2. إنشاء صفقة إن توفر عنوان الصفقة
        deal = None
        if data.deal_title and data.deal_title.strip():
            deal = Deal(
                title=data.deal_title.strip(),
                value=data.deal_value,
                currency=data.deal_currency,
                stage=stage_enum,
                contact_id=contact.id,
                assigned_to_user_id=current_user_id,
            )
            db.add(deal)
            await db.flush()

        # 3. تسجيل التفاعل والمحادثة
        try:
            channel_enum = InteractionChannel(data.channel)
        except ValueError:
            channel_enum = InteractionChannel.WHATSAPP

        interaction = Interaction(
            contact_id=contact.id,
            user_id=current_user_id,
            channel=channel_enum,
            summary=data.interaction_summary[:255] if data.interaction_summary else None,
            normalized_msa_summary=data.interaction_summary,
            ai_sentiment=data.customer_sentiment,
            raw_text=data.raw_text or data.interaction_summary,
            extracted_json={
                "sentiment": data.customer_sentiment,
                "key_objections": data.key_objections,
                "deal_value": str(data.deal_value),
            },
        )
        db.add(interaction)
        await db.flush()
        await audit_service.log_event(
            db=db,
            action="AI_REVIEW_COMMIT",
            entity_type="contact",
            entity_id=contact.id,
            actor=actor,
            summary=f"اعتماد وحفظ مخرجات الاستخراج الذكي للعميل {contact.name}",
            changes={
                "is_new_contact": is_new_contact,
                "deal_id": deal.id if deal else None,
                "channel": channel_enum.value,
            },
        )
        await db.commit()
        await db.refresh(contact)

        # نشر أحداث الدومين في الناقل الحدثي المركزي لتشغيل مسارات العمل وإشعارات المبيعات
        if is_new_contact:
            try:
                await event_bus.publish(
                    CustomerEvent(
                        name=EventTypes.CONTACT_CREATED,
                        contact_id=contact.id,
                        actor_user_id=current_user_id,
                        payload={
                            "contact_id": contact.id,
                            "name": contact.name,
                            "email": contact.email,
                            "phone": contact.phone,
                            "stage": contact.stage.value,
                            "company": contact.company,
                        },
                    ),
                    db=db,
                )
            except Exception as e:
                logger.warning(f"تعذر نشر حدث إنشاء العميل في AI service: {e}")

        if deal:
            try:
                await event_bus.publish(
                    CustomerEvent(
                        name=EventTypes.DEAL_CREATED,
                        contact_id=contact.id,
                        actor_user_id=current_user_id,
                        payload={
                            "deal_id": deal.id,
                            "title": deal.title,
                            "value": float(deal.value or 0),
                            "currency": deal.currency,
                            "stage": deal.stage.value,
                        },
                    ),
                    db=db,
                )
            except Exception as e:
                logger.warning(f"تعذر نشر حدث إنشاء الصفقة في AI service: {e}")

        # 4. إدراج مهمة توليد المتجهات الدلالية في الخلفية
        deal_id = deal.id if deal else None
        await cls._enqueue_review_embeddings(contact.id, interaction.id, deal_id)

        return {
            "contact_id": contact.id,
            "contact_name": contact.name,
            "deal_id": deal_id,
            "interaction_id": interaction.id,
        }


ai_service = NexusAIService()
