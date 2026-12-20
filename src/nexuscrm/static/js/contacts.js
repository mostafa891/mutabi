/**
 * NexusCRM — Contacts Module Client-side UI Controller
 * يتولى تفاعلات المتصفح للعملاء: التحديد الجماعي، النوافذ المنبثقة، والفرز والتصفية
 */

var targetDeleteContactId = window.targetDeleteContactId || null;
var targetPermanentDeleteId = window.targetPermanentDeleteId || null;
var isBulkDelete = window.isBulkDelete || false;

function openDeleteModal(id, name) {
    isBulkDelete = false;
    targetDeleteContactId = id;
    const nameEl = document.getElementById("delete-contact-name");
    if (nameEl) nameEl.textContent = name;
    const modal = document.getElementById("delete_modal");
    if (modal) modal.showModal();
}

function confirmDeleteContact() {
    const modal = document.getElementById("delete_modal");
    if (modal) modal.close();

    if (isBulkDelete) {
        isBulkDelete = false;
        const ids = getSelectedContactIds();
        if (!ids.length) return;

        const formData = new FormData();
        ids.forEach(id => formData.append('contact_ids', id));

        fetch('/contacts/bulk/delete', {
            method: 'POST',
            body: formData,
        }).then(res => {
            if (res.ok) {
                clearAllSelections();
                refreshCurrentView();
                document.dispatchEvent(new CustomEvent('showToast', {
                    detail: { message: 'تم نقل العملاء المحددين إلى سلة المحذوفات بنجاح.', type: 'info' }
                }));
            } else {
                document.dispatchEvent(new CustomEvent('showToast', {
                    detail: { message: 'حدث خطأ أثناء نقل العملاء إلى سلة المحذوفات.', type: 'error' }
                }));
            }
        });
        return;
    }

    if (!targetDeleteContactId) return;
    htmx.ajax('DELETE', '/contacts/' + targetDeleteContactId, {
        target: '#contact-row-' + targetDeleteContactId,
        swap: 'outerHTML swap:300ms'
    });
}

function openPermanentDeleteModal(id, name) {
    targetPermanentDeleteId = id;
    const nameEl = document.getElementById("permanent-delete-contact-name");
    if (nameEl) nameEl.textContent = name;
    const modal = document.getElementById("permanent_delete_modal");
    if (modal) modal.showModal();
}

function confirmPermanentDeleteContact() {
    if (!targetPermanentDeleteId) return;
    const modal = document.getElementById("permanent_delete_modal");
    if (modal) modal.close();

    htmx.ajax('DELETE', '/contacts/' + targetPermanentDeleteId + '/permanent', {
        target: '#contact-row-' + targetPermanentDeleteId,
        swap: 'outerHTML swap:300ms'
    });
}

function setTabActive(isTrash) {
    const hiddenInput = document.getElementById("view-deleted-input");
    if (hiddenInput) hiddenInput.value = isTrash ? "true" : "false";

    const activeTab = document.getElementById("tab-active-contacts");
    const trashTab = document.getElementById("tab-trash-contacts");
    const activeBadge = document.getElementById("active-badge");
    const trashBadge = document.getElementById("trash-badge");

    if (isTrash) {
        if (activeTab) activeTab.className = "tab tab-sm sm:tab-md gap-2 rounded-lg text-base-content/70 hover:text-base-content";
        if (trashTab) trashTab.className = "tab tab-sm sm:tab-md gap-2 rounded-lg tab-active font-bold text-white bg-error";
        if (activeBadge) activeBadge.className = "badge badge-sm badge-ghost font-mono";
        if (trashBadge) trashBadge.className = "badge badge-sm badge-neutral text-white font-mono";
    } else {
        if (activeTab) activeTab.className = "tab tab-sm sm:tab-md gap-2 rounded-lg tab-active font-bold text-primary-content bg-primary";
        if (trashTab) trashTab.className = "tab tab-sm sm:tab-md gap-2 rounded-lg text-base-content/70 hover:text-base-content";
        if (activeBadge) activeBadge.className = "badge badge-sm badge-neutral font-mono";
        if (trashBadge) trashBadge.className = "badge badge-sm badge-ghost font-mono";
    }
    clearAllSelections();
}

function switchToActiveView() {
    setTabActive(false);
}

// ==========================================
// منطق التحديد الجماعي والإجراءات المجمعة (Bulk Actions)
// ==========================================
function getSelectedContactIds() {
    const checkboxes = document.querySelectorAll('.contact-bulk-checkbox:checked');
    return Array.from(checkboxes).map(cb => cb.value);
}

function updateBulkActionBar() {
    const ids = getSelectedContactIds();
    const bar = document.getElementById('bulk-action-bar');
    const countSpan = document.getElementById('selected-count');
    if (countSpan) countSpan.textContent = ids.length;

    if (bar) {
        if (ids.length > 0) {
            bar.classList.remove('hidden');
        } else {
            bar.classList.add('hidden');
        }
    }
}

function toggleSelectAll(checked) {
    const checkboxes = document.querySelectorAll('.contact-bulk-checkbox');
    checkboxes.forEach(cb => cb.checked = checked);
    updateBulkActionBar();
}

function clearAllSelections() {
    const checkboxes = document.querySelectorAll('.contact-bulk-checkbox');
    checkboxes.forEach(cb => cb.checked = false);
    const selectAllTable = document.getElementById('select-all-table');
    if (selectAllTable) selectAllTable.checked = false;
    const selectAllGrid = document.getElementById('select-all-grid');
    if (selectAllGrid) selectAllGrid.checked = false;
    updateBulkActionBar();
}

function executeBulkStage() {
    const ids = getSelectedContactIds();
    const stageSelect = document.getElementById('bulk-stage-select');
    const stage = stageSelect ? stageSelect.value : null;

    if (!ids.length) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'يرجى تحديد عميل واحد على الأقل', type: 'warning' }
        }));
        return;
    }
    if (!stage) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'يرجى اختيار المرحلة المراد الانتقال إليها', type: 'warning' }
        }));
        return;
    }

    const formData = new FormData();
    formData.append('stage', stage);
    ids.forEach(id => formData.append('contact_ids', id));

    fetch('/contacts/bulk/stage', {
        method: 'POST',
        body: formData,
    }).then(res => {
        if (res.ok) {
            clearAllSelections();
            refreshCurrentView();
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تم تحديث مراحل العملاء المحددين بنجاح', type: 'success' }
            }));
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'حدث خطأ أثناء تحديث مراحل العملاء المحددين', type: 'error' }
            }));
        }
    });
}

function executeBulkDelete() {
    const ids = getSelectedContactIds();
    if (!ids.length) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'يرجى تحديد عميل واحد على الأقل للحذف', type: 'warning' }
        }));
        return;
    }

    isBulkDelete = true;
    targetDeleteContactId = null;
    const nameEl = document.getElementById("delete-contact-name");
    if (nameEl) nameEl.textContent = `${ids.length} عملاء محددين`;
    const modal = document.getElementById("delete_modal");
    if (modal) modal.showModal();
}

function refreshCurrentView() {
    const searchInput = document.getElementById('contact-search-input');
    const stageSelect = document.getElementById('stage-filter-select');
    const prioritySelect = document.getElementById('priority-filter-select');
    const sortSelect = document.getElementById('sort-by-select');
    const sortOrderInput = document.getElementById('sort-order-input');
    const isTrash = document.getElementById('view-deleted-input')?.value === 'true';
    const viewType = document.getElementById('view-type-input')?.value || 'table';

    const params = new URLSearchParams();
    if (searchInput && searchInput.value) params.append('query', searchInput.value);
    if (stageSelect && stageSelect.value) params.append('stage', stageSelect.value);
    if (prioritySelect && prioritySelect.value) params.append('priority', prioritySelect.value);
    if (sortSelect && sortSelect.value) params.append('sort_by', sortSelect.value);
    if (sortOrderInput && sortOrderInput.value) params.append('sort_order', sortOrderInput.value);
    params.append('view_deleted', isTrash ? 'true' : 'false');
    params.append('view_type', viewType);

    htmx.ajax('GET', '/contacts?' + params.toString(), {
        target: '#contacts-table-container',
        swap: 'outerHTML'
    });
}

function switchViewType(type) {
    const viewTypeInput = document.getElementById('view-type-input');
    if (viewTypeInput) viewTypeInput.value = type;

    const tableBtn = document.getElementById('view-table-btn');
    const gridBtn = document.getElementById('view-grid-btn');
    if (type === 'grid') {
        if (gridBtn) gridBtn.className = "join-item btn btn-xs sm:btn-sm btn-active btn-neutral";
        if (tableBtn) tableBtn.className = "join-item btn btn-xs sm:btn-sm btn-ghost text-base-content/60";
    } else {
        if (tableBtn) tableBtn.className = "join-item btn btn-xs sm:btn-sm btn-active btn-neutral";
        if (gridBtn) gridBtn.className = "join-item btn btn-xs sm:btn-sm btn-ghost text-base-content/60";
    }
    refreshCurrentView();
}

function changeSort(field) {
    const sortSelect = document.getElementById('sort-by-select');
    const sortOrderInput = document.getElementById('sort-order-input');
    if (!sortSelect || !sortOrderInput) return;

    if (sortSelect.value === field) {
        sortOrderInput.value = (sortOrderInput.value === 'asc') ? 'desc' : 'asc';
    } else {
        sortSelect.value = field;
        sortOrderInput.value = 'desc';
    }
    refreshCurrentView();
}

document.addEventListener("contactSaved", function() {
    const modal = document.getElementById("contact_modal");
    if (modal) modal.close();
    clearAllSelections();
});

document.addEventListener("dealSaved", function() {
    const modal = document.getElementById("deal_modal");
    if (modal) modal.close();
    refreshCurrentView();
});

function checkTableEmpty() {
    setTimeout(function() {
        const tbody = document.getElementById("contacts-table-body");
        if (tbody && tbody.children.length === 0) {
            refreshCurrentView();
        }
    }, 350);
}

document.addEventListener("contactDeleted", checkTableEmpty);
document.addEventListener("contactRestored", checkTableEmpty);
document.addEventListener("contactPurged", checkTableEmpty);

function triggerContactsExport(e) {
    if (e && typeof e.preventDefault === "function") e.preventDefault();
    const params = new URLSearchParams();
    const searchVal = document.getElementById("contact-search-input")?.value;
    if (searchVal) params.set("query", searchVal);
    const stageVal = document.getElementById("stage-filter-select")?.value;
    if (stageVal) params.set("stage", stageVal);
    const priorityVal = document.getElementById("priority-filter-select")?.value;
    if (priorityVal) params.set("priority", priorityVal);
    const viewDeleted = document.getElementById("view-deleted-input")?.value;
    if (viewDeleted === "true") params.set("include_deleted", "true");

    document.dispatchEvent(new CustomEvent("showToast", {
        detail: { message: "جاري تجهيز وتصدير ملف العملاء بصيغة CSV لـ Excel وفقاً للفلاتر الحالية...", type: "info" }
    }));

    window.location.href = "/contacts/export?" + params.toString();
}

// ==========================================
// استيراد جهات الاتصال من ملفات CSV (Import Modal)
// ==========================================
function handleFileSelect(input) {
    if (input.files && input.files[0]) {
        const file = input.files[0];
        const nameEl = document.getElementById('selected-file-name');
        const badgeEl = document.getElementById('selected-file-badge');
        if (nameEl) nameEl.textContent = file.name + ' (' + (file.size / 1024).toFixed(1) + ' KB)';
        if (badgeEl) badgeEl.classList.remove('hidden');
    }
}

// ==========================================
// إدارة سجل التفاعلات والأنشطة (Interaction Timeline)
// ==========================================
var pendingDeleteContactId = window.pendingDeleteContactId || null;
var pendingDeleteInteractionId = window.pendingDeleteInteractionId || null;

function openDeleteInteractionModal(contactId, interactionId) {
    pendingDeleteContactId = contactId;
    pendingDeleteInteractionId = interactionId;
    const modal = document.getElementById('delete_interaction_modal');
    if (modal && typeof modal.showModal === 'function') modal.showModal();
}

function confirmDeleteInteraction() {
    if (!pendingDeleteContactId || !pendingDeleteInteractionId) return;
    const cid = pendingDeleteContactId;
    const iid = pendingDeleteInteractionId;
    const item = document.getElementById(`interaction-item-${iid}`);

    fetch(`/contacts/${cid}/interactions/${iid}`, {
        method: 'DELETE',
        headers: { 'HX-Request': 'true' }
    }).then(res => {
        const modal = document.getElementById('delete_interaction_modal');
        if (modal && typeof modal.close === 'function') modal.close();
        if (res.ok) {
            if (item) {
                item.classList.add('opacity-0', 'transition-opacity', 'duration-300');
                setTimeout(() => item.remove(), 300);
            }
            const countBadge = document.getElementById('interactions-count');
            if (countBadge) {
                const current = parseInt(countBadge.textContent.trim()) || 0;
                countBadge.textContent = Math.max(0, current - 1);
            }
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تم حذف النشاط بنجاح.', type: 'info' }
            }));
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تعذر حذف النشاط.', type: 'error' }
            }));
        }
    }).catch(err => {
        console.error('Delete interaction error:', err);
    });
}

// ==========================================
// دوال صفحة تفاصيل العميل (Contact Detail View)
// ==========================================
function confirmDetailDelete(explicitId) {
    const id = explicitId || document.getElementById('contact-detail-root')?.dataset.contactId;
    if (!id) return;
    const modal = document.getElementById("delete_modal");
    if (modal && typeof modal.close === 'function') modal.close();

    htmx.ajax('DELETE', '/contacts/' + id, {
        swap: 'none'
    }).then(() => {
        window.location.href = '/contacts';
    });
}

function confirmDetailPermanentDelete(explicitId) {
    const id = explicitId || document.getElementById('contact-detail-root')?.dataset.contactId;
    if (!id) return;
    const modal = document.getElementById("permanent_delete_modal");
    if (modal && typeof modal.close === 'function') modal.close();

    htmx.ajax('DELETE', '/contacts/' + id + '/permanent', {
        swap: 'none'
    }).then(() => {
        window.location.href = '/contacts';
    });
}

// مستمعات الأحداث التلقائية لإعادة تحميل صفحة تفاصيل العميل عند حفظ التغييرات
document.addEventListener("contactRestored", function () {
    if (document.getElementById('contact-detail-root')) {
        window.location.reload();
    }
});

document.addEventListener("ticketSaved", function () {
    const modal = document.getElementById("ticket_modal");
    if (modal && typeof modal.close === 'function') modal.close();
    if (document.getElementById('contact-detail-root')) {
        window.location.reload();
    }
});

document.addEventListener("closeAiModal", function () {
    const modal = document.getElementById("ai_extract_modal");
    if (modal && typeof modal.close === 'function') modal.close();
    if (typeof refreshCurrentView === 'function') {
        refreshCurrentView();
    } else {
        window.location.reload();
    }
});

// حماية مؤشر التمرير ومنع تجميد الشاشة عند التبديل بـ HTMX أو إغلاق النوافذ والدرج (Scroll-Lock Protection)
document.addEventListener("close", function (e) {
    if (e.target && e.target.tagName === "DIALOG") {
        if (document.body) {
            document.body.style.overflow = "";
        }
    }
}, true);

document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
        if (document.body) {
            document.body.style.overflow = "";
        }
    }
});
