"""
NexusCRM — Central Domain Event Bus.
Provides unified publish/subscribe dispatch for domain events with fault isolation.
"""

import inspect
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.events import CustomerEvent

logger = logging.getLogger(__name__)

EventHandler = Callable[[CustomerEvent, AsyncSession | None], Awaitable[None]]


class NexusEventBus:
    """
    Central reactive domain event bus:
    - Connects system modules (pipeline, tickets, AI, workflows, notifications).
    - Decouples side effects so listener failures do not abort the primary transaction.
    - Supports subscribing to a specific event (e.g., `'deal.won'`) or wildcard `'*'`.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)

    def subscribe(self, event_name: str, handler: EventHandler) -> None:
        """Register a handler for a specific event name or `'*'` for all events."""
        if handler not in self._handlers[event_name]:
            self._handlers[event_name].append(handler)
            logger.debug(
                "تم تسجيل المستمع '%s' للحدث '%s'",
                getattr(handler, "__name__", repr(handler)),
                event_name,
            )

    def on(self, event_name: str) -> Callable[[EventHandler], EventHandler]:
        """Decorator to subscribe an event handler to the given event name."""

        def decorator(handler: EventHandler) -> EventHandler:
            self.subscribe(event_name, handler)
            return handler

        return decorator

    def unsubscribe(self, event_name: str, handler: EventHandler) -> None:
        """Unregister a previously subscribed event handler."""
        if event_name in self._handlers and handler in self._handlers[event_name]:
            self._handlers[event_name].remove(handler)

    async def publish(
        self,
        event: CustomerEvent,
        db: AsyncSession | None = None,
    ) -> None:
        """
        Publish a domain event to all matching subscribers:
        - Invokes handlers registered for `event.name` as well as wildcard `'*'` handlers.
        - Isolates failures (and wraps DB-aware handlers in nested savepoints) so one failing handler
          neither blocks other handlers nor poisons the caller's transaction.
        """
        target_handlers: list[EventHandler] = list(self._handlers.get(event.name, []))
        wildcard_handlers: list[EventHandler] = list(self._handlers.get("*", []))

        all_handlers = target_handlers + [h for h in wildcard_handlers if h not in target_handlers]

        if not all_handlers:
            logger.debug("لا يوجد مستمعون مسجلون للحدث: %s (id=%s)", event.name, event.event_id)
            return

        logger.info(
            "نشر حدث الدومين '%s' (id=%s, contact_id=%s) إلى %d مستمعين",
            event.name,
            event.event_id,
            event.contact_id,
            len(all_handlers),
        )

        for handler in all_handlers:
            handler_name = getattr(handler, "__name__", repr(handler))
            try:
                # التحقق مما إذا كان المستمع يقبل معامل db أم يكتفي بالحدث
                sig = inspect.signature(handler)
                params_count = len(sig.parameters)
                if params_count >= 2:
                    # عزل عمليات المستمع داخل SAVEPOINT متداخلة لحماية المعاملة الأصلية من التسميم
                    if isinstance(db, AsyncSession):
                        async with db.begin_nested():
                            await handler(event, db)
                    else:
                        await handler(event, db)
                else:
                    await handler(event)  # type: ignore[call-arg]
            except Exception as exc:
                # تسجيل الخطأ مع الاستمرار دون رمي استثناء لحماية المعاملة الأساسية
                logger.error(
                    "تعثر تنفيذ المستمع '%s' للحدث '%s' (id=%s): %s",
                    handler_name,
                    event.name,
                    event.event_id,
                    exc,
                    exc_info=True,
                )

    def clear(self) -> None:
        """Clear all registered event handlers (intended for isolated test teardown)."""
        self._handlers.clear()


# النسخة المركزية العامة للناقل الحدثي في التطبيق
event_bus = NexusEventBus()
