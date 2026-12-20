/**
 * NexusCRM — Tickets Kanban Controller
 * إدارة لوحة كانبان تذاكر الدعم الفني، السحب والإفلات عبر SortableJS، والتحديث اللحظي بـ HTMX مع التراجع التلقائي (Rollback)
 */

function initTicketsKanban() {
    const board = document.querySelector('[data-tickets-kanban]');
    if (!board || typeof Sortable === 'undefined') return;

    const dropzones = board.querySelectorAll('.ticket-kanban-dropzone');
    dropzones.forEach((zone) => {
        if (zone._sortableInstance) {
            zone._sortableInstance.destroy();
        }

        zone._sortableInstance = new Sortable(zone, {
            group: 'tickets-kanban-group',
            animation: 180,
            ghostClass: 'opacity-40',
            chosenClass: 'scale-[1.02]',
            dragClass: 'shadow-2xl',
            delay: 80,
            delayOnTouchOnly: true,
            draggable: '.ticket-kanban-card',
            handle: '.ticket-kanban-card',
            onStart: function() {
                window.isDraggingTicket = true;
            },
            onEnd: function(evt) {
                window.isDraggingTicket = false;
                const card = evt.item;
                const ticketId = card.getAttribute('data-ticket-id');
                const newStatus = evt.to.getAttribute('data-status');
                const oldStatus = evt.from.getAttribute('data-status');
                const oldIndex = evt.oldIndex;

                if (!ticketId || !newStatus || newStatus === oldStatus) return;

                const rollback = () => {
                    if (evt.from && evt.from.children) {
                        if (oldIndex < evt.from.children.length) {
                            evt.from.insertBefore(card, evt.from.children[oldIndex]);
                        } else {
                            evt.from.appendChild(card);
                        }
                    }
                    card.setAttribute('data-status', oldStatus);
                };

                // تحديث سمة الحالة فورياً على الكارت لمنع التضارب
                card.setAttribute('data-status', newStatus);

                if (typeof htmx !== 'undefined') {
                    htmx.ajax('PATCH', `/tickets/${ticketId}/move-status`, {
                        target: `#ticket-card-${ticketId}`,
                        swap: 'outerHTML',
                        values: { new_status: newStatus }
                    }).catch(() => {
                        rollback();
                        document.dispatchEvent(new CustomEvent('showToast', {
                            detail: { message: 'تعذر تحديث حالة التذكرة.', type: 'error' }
                        }));
                    });
                }
            }
        });
    });
}

document.addEventListener('DOMContentLoaded', initTicketsKanban);
document.body.addEventListener('htmx:afterSwap', function(evt) {
    if (evt.detail.target && (evt.detail.target.id === 'tickets-table-container' || evt.detail.target.id === 'tickets-board-container' || evt.detail.target.matches?.('[data-tickets-kanban]'))) {
        initTicketsKanban();
    }
});
document.body.addEventListener('htmx:afterSettle', function() {
    if (!window.isDraggingTicket) {
        initTicketsKanban();
    }
});
document.body.addEventListener('htmx:oobAfterSwap', function() {
    if (!window.isDraggingTicket) {
        initTicketsKanban();
    }
});
