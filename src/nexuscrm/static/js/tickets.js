/**
 * NexusCRM — Tickets Module Client-side Controller
 * يتولى إدارة تذاكر الدعم الفني: التبويب، الحذف وسلة المحذوفات، والتصدير لـ CSV
 */

var activeTicketDeleteId = window.activeTicketDeleteId || null;
var activePermanentTicketDeleteId = window.activePermanentTicketDeleteId || null;

function openDeleteTicketModal(ticketId, ticketTitle) {
    activeTicketDeleteId = ticketId;
    const titleEl = document.getElementById('delete-ticket-title');
    if (titleEl) titleEl.textContent = ticketTitle || `#${ticketId}`;
    const modal = document.getElementById('delete_ticket_modal');
    if (modal && typeof modal.showModal === 'function') modal.showModal();
}

function confirmDeleteTicket() {
    if (!activeTicketDeleteId) return;
    const id = activeTicketDeleteId;
    const row = document.getElementById(`ticket-row-${id}`);

    fetch(`/tickets/${id}`, {
        method: 'DELETE',
        headers: {
            'HX-Request': 'true'
        }
    }).then(res => {
        const modal = document.getElementById('delete_ticket_modal');
        if (modal && typeof modal.close === 'function') modal.close();

        if (res.ok) {
            if (row) {
                row.classList.add('opacity-0', 'transition-opacity', 'duration-300');
                setTimeout(() => row.remove(), 300);
            }
            document.dispatchEvent(new CustomEvent('ticketDeleted', { detail: { id } }));
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تم نقل التذكرة إلى سلة المحذوفات بنجاح.', type: 'info' }
            }));
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تعذر حذف التذكرة. يرجى المحاولة لاحقاً.', type: 'error' }
            }));
        }
    }).catch(err => {
        console.error('Delete ticket error:', err);
    });
}

function openPermanentDeleteTicketModal(ticketId, ticketTitle) {
    activePermanentTicketDeleteId = ticketId;
    const titleEl = document.getElementById('permanent-delete-ticket-title');
    if (titleEl) titleEl.textContent = ticketTitle || `#${ticketId}`;
    const modal = document.getElementById('permanent_delete_ticket_modal');
    if (modal && typeof modal.showModal === 'function') modal.showModal();
}

function confirmPermanentDeleteTicket() {
    if (!activePermanentTicketDeleteId) return;
    const id = activePermanentTicketDeleteId;
    const row = document.getElementById(`ticket-row-${id}`);

    fetch(`/tickets/${id}/purge`, {
        method: 'DELETE',
        headers: {
            'HX-Request': 'true'
        }
    }).then(res => {
        const modal = document.getElementById('permanent_delete_ticket_modal');
        if (modal && typeof modal.close === 'function') modal.close();

        if (res.ok) {
            if (row) {
                row.classList.add('opacity-0', 'transition-opacity', 'duration-300');
                setTimeout(() => row.remove(), 300);
            }
            document.dispatchEvent(new CustomEvent('ticketPurged', { detail: { id } }));
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تم الحذف النهائي للتذكرة من قاعدة البيانات.', type: 'success' }
            }));
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تعذر حذف التذكرة نهائياً.', type: 'error' }
            }));
        }
    }).catch(err => {
        console.error('Permanent delete error:', err);
    });
}

function setTicketTabActive(isDeleted) {
    const activeTab = document.getElementById('tab-active-tickets');
    const trashTab = document.getElementById('tab-trash-tickets');
    const viewDeletedInput = document.getElementById('tickets-view-deleted-input');

    if (viewDeletedInput) {
        viewDeletedInput.value = isDeleted ? 'true' : 'false';
    }

    if (activeTab && trashTab) {
        const baseCls = 'tab tab-sm sm:tab-md flex-1 sm:flex-initial h-auto min-h-9 py-1.5 px-3 gap-2 rounded-lg whitespace-nowrap inline-flex items-center justify-center text-xs sm:text-sm';
        if (isDeleted) {
            activeTab.className = baseCls + ' text-base-content/70 hover:text-base-content';
            trashTab.className = baseCls + ' tab-active font-bold text-white bg-error';
        } else {
            activeTab.className = baseCls + ' tab-active font-bold text-primary-content bg-primary';
            trashTab.className = baseCls + ' text-base-content/70 hover:text-base-content';
        }
    }
    clearAllTicketsSelections();
}

function triggerTicketsExport() {
    const params = new URLSearchParams();
    const search = document.getElementById('tickets-search-input')?.value;
    if (search) params.set('search', search);
    const status = document.getElementById('tickets-status-filter')?.value;
    if (status) params.set('status', status);
    const priority = document.getElementById('tickets-priority-filter')?.value;
    if (priority) params.set('priority', priority);

    document.dispatchEvent(new CustomEvent('showToast', {
        detail: { message: 'جاري تجهيز وتصدير ملف تذاكر الدعم الفني بصيغة CSV لـ Excel...', type: 'info' }
    }));

    window.location.href = '/tickets/export?' + params.toString();
}

// --- إدارة التحديد والإجراءات الجماعية لجدول التذاكر ---
var selectedTicketIds = window.selectedTicketIds || new Set();

function toggleSelectAllTickets(checked) {
    const checkboxes = document.querySelectorAll('.ticket-row-checkbox');
    checkboxes.forEach(cb => {
        cb.checked = checked;
        if (checked) {
            selectedTicketIds.add(cb.value);
        } else {
            selectedTicketIds.delete(cb.value);
        }
    });
    updateTicketsBulkBar();
}

function updateTicketsBulkActionState() {
    selectedTicketIds.clear();
    const checkboxes = document.querySelectorAll('.ticket-row-checkbox:checked');
    checkboxes.forEach(cb => selectedTicketIds.add(cb.value));

    const allCheckboxes = document.querySelectorAll('.ticket-row-checkbox');
    const selectAll = document.getElementById('select-all-tickets');
    if (selectAll && allCheckboxes.length > 0) {
        selectAll.checked = checkboxes.length === allCheckboxes.length;
    }
    updateTicketsBulkBar();
}

function updateTicketsBulkBar() {
    const bar = document.getElementById('tickets-bulk-action-bar');
    const countEl = document.getElementById('tickets-selected-count');
    const count = selectedTicketIds.size;
    if (countEl) countEl.textContent = count;
    if (bar) {
        if (count > 0) {
            bar.classList.remove('hidden');
        } else {
            bar.classList.add('hidden');
        }
    }
}

function clearAllTicketsSelections() {
    selectedTicketIds.clear();
    const checkboxes = document.querySelectorAll('.ticket-row-checkbox');
    checkboxes.forEach(cb => { cb.checked = false; });
    const selectAll = document.getElementById('select-all-tickets');
    if (selectAll) selectAll.checked = false;
    updateTicketsBulkBar();
}

function executeTicketsBulkStatus() {
    const statusSelect = document.getElementById('tickets-bulk-status-select');
    const newStatus = statusSelect ? statusSelect.value : '';
    if (!newStatus) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'يرجى اختيار الحالة المراد تطبيقها أولاً', type: 'warning' }
        }));
        return;
    }
    if (selectedTicketIds.size === 0) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'لم يتم تحديد أي تذاكر', type: 'warning' }
        }));
        return;
    }

    const formData = new FormData();
    selectedTicketIds.forEach(id => formData.append('ticket_ids', id));
    formData.append('status', newStatus);

    fetch('/tickets/bulk/status', {
        method: 'POST',
        headers: { 'HX-Request': 'true' },
        body: formData
    }).then(res => {
        if (res.ok) {
            clearAllTicketsSelections();
            htmx.ajax('GET', '/tickets', { target: '#tickets-table-container', swap: 'outerHTML' });
            document.dispatchEvent(new CustomEvent('ticketSaved'));
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تعذر تحديث التذاكر المحددة', type: 'error' }
            }));
        }
    }).catch(err => {
        console.error('Bulk status error:', err);
    });
}

function executeTicketsBulkDelete() {
    if (selectedTicketIds.size === 0) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'لم يتم تحديد أي تذاكر', type: 'warning' }
        }));
        return;
    }
    const confirmMsg = `هل أنت متأكد من نقل ${selectedTicketIds.size} تذاكر إلى سلة المحذوفات؟`;
    window.showConfirmDialog(confirmMsg, function () {
        const formData = new FormData();
        selectedTicketIds.forEach(id => formData.append('ticket_ids', id));

        fetch('/tickets/bulk/delete', {
            method: 'POST',
            headers: { 'HX-Request': 'true' },
            body: formData
        }).then(res => {
            if (res.ok) {
                clearAllTicketsSelections();
                htmx.ajax('GET', '/tickets', { target: '#tickets-table-container', swap: 'outerHTML' });
                document.dispatchEvent(new CustomEvent('ticketDeleted'));
            } else {
                document.dispatchEvent(new CustomEvent('showToast', {
                    detail: { message: 'تعذر حذف التذاكر المحددة', type: 'error' }
                }));
            }
        }).catch(err => {
            console.error('Bulk delete error:', err);
        });
    });
}

// إغلاق النافذة المنبثقة فور تلقي حدث حفظ التذكرة بنجاح من الخادم
document.addEventListener('ticketSaved', function () {
    const modal = document.getElementById('ticket_modal');
    if (modal && typeof modal.close === 'function') {
        modal.close();
    }
});
