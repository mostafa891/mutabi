/**
 * NexusCRM — Sales Pipeline & Deals Client-side Controller
 * يتولى إدارة صفقات المبيعات: لوحة الكانبان، السحب والإفلات، الحذف وسلة المحذوفات، وتغيير طرق العرض
 */

var activeDealDeleteId = window.activeDealDeleteId || null;
var activePermanentDealDeleteId = window.activePermanentDealDeleteId || null;

function openDeleteDealModal(dealId, dealTitle) {
    activeDealDeleteId = dealId;
    const titleEl = document.getElementById('delete-deal-title');
    if (titleEl) titleEl.textContent = dealTitle || `#${dealId}`;
    const modal = document.getElementById('delete_deal_modal');
    if (modal && typeof modal.showModal === 'function') modal.showModal();
}

function confirmDeleteDeal(explicitId) {
    const id = explicitId || activeDealDeleteId;
    if (!id) return;
    const row = document.getElementById(`deal-row-${id}`);
    const card = document.getElementById(`deal-card-${id}`);

    fetch(`/pipeline/deals/${id}`, {
        method: 'DELETE',
        headers: {
            'HX-Request': 'true'
        }
    }).then(res => {
        const modal = document.getElementById('delete_deal_modal');
        if (modal && typeof modal.close === 'function') modal.close();

        if (res.ok) {
            if (row || card) {
                if (row) {
                    row.classList.add('opacity-0', 'transition-opacity', 'duration-300');
                    setTimeout(() => row.remove(), 300);
                }
                if (card) {
                    card.classList.add('opacity-0', 'transition-opacity', 'duration-300');
                    setTimeout(() => card.remove(), 300);
                }
                document.dispatchEvent(new CustomEvent('dealDeleted', { detail: { id } }));
                document.dispatchEvent(new CustomEvent('showToast', {
                    detail: { message: 'تم نقل الصفقة إلى سلة المحذوفات بنجاح.', type: 'info' }
                }));
                htmx.trigger(document.body, 'dealSaved');
            } else {
                window.location.href = '/pipeline';
            }
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تعذر حذف الصفقة.', type: 'error' }
            }));
        }
    }).catch(err => {
        console.error('Delete deal error:', err);
    });
}

function openPermanentDeleteDealModal(dealId, dealTitle) {
    activePermanentDealDeleteId = dealId;
    const titleEl = document.getElementById('permanent-delete-deal-title');
    if (titleEl) titleEl.textContent = dealTitle || `#${dealId}`;
    const modal = document.getElementById('permanent_delete_deal_modal');
    if (modal && typeof modal.showModal === 'function') modal.showModal();
}

function confirmPermanentDeleteDeal() {
    if (!activePermanentDealDeleteId) return;
    const id = activePermanentDealDeleteId;
    const row = document.getElementById(`deal-row-${id}`);

    fetch(`/pipeline/deals/${id}/purge`, {
        method: 'DELETE',
        headers: {
            'HX-Request': 'true'
        }
    }).then(res => {
        const modal = document.getElementById('permanent_delete_deal_modal');
        if (modal && typeof modal.close === 'function') modal.close();

        if (res.ok) {
            if (row) {
                row.classList.add('opacity-0', 'transition-opacity', 'duration-300');
                setTimeout(() => row.remove(), 300);
            }
            document.dispatchEvent(new CustomEvent('dealPurged', { detail: { id } }));
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تم الحذف النهائي للصفقة من قاعدة البيانات.', type: 'success' }
            }));
            htmx.trigger(document.body, 'dealSaved');
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تعذر حذف الصفقة نهائياً.', type: 'error' }
            }));
        }
    }).catch(err => {
        console.error('Purge deal error:', err);
    });
}

function confirmDealDetailDelete(dealId) {
    const modal = document.getElementById("delete_deal_modal");
    if (modal && typeof modal.close === 'function') modal.close();
    htmx.ajax('DELETE', `/pipeline/deals/${dealId}`, {
        swap: 'none'
    }).then(() => {
        window.location.href = '/pipeline';
    });
}

function switchPipelineView(viewType) {
    const typeInput = document.getElementById('deals-view-type-input');
    const kanbanBtn = document.getElementById('view-kanban-btn');
    const tableBtn = document.getElementById('view-table-btn');
    const viewDeletedInput = document.getElementById('deals-view-deleted-input');
    const isDeleted = viewDeletedInput && viewDeletedInput.value === 'true';
    const searchFilterRow = document.getElementById('deals-search-filter-row');

    if (typeInput) typeInput.value = viewType;

    // إظهار شريط البحث والفلترة فقط في وضع الجدول وسلة المحذوفات وإخفاؤه في الكانبان
    if (searchFilterRow) {
        if (viewType === 'table' || isDeleted) {
            searchFilterRow.classList.remove('hidden');
        } else {
            searchFilterRow.classList.add('hidden');
        }
    }

    if (kanbanBtn && tableBtn) {
        if (viewType === 'kanban' && !isDeleted) {
            kanbanBtn.className = 'join-item btn btn-xs sm:btn-sm gap-1.5 btn-active btn-neutral';
            tableBtn.className = 'join-item btn btn-xs sm:btn-sm gap-1.5 btn-ghost text-base-content/60';
        } else {
            tableBtn.className = 'join-item btn btn-xs sm:btn-sm gap-1.5 btn-active btn-neutral';
            kanbanBtn.className = 'join-item btn btn-xs sm:btn-sm gap-1.5 btn-ghost text-base-content/60';
        }
    }

    clearAllDealsSelections();

    const params = new URLSearchParams();
    params.set('view_type', viewType);
    if (isDeleted) params.set('view_deleted', 'true');
    const search = document.getElementById('deals-search-input')?.value;
    if (search && (viewType === 'table' || isDeleted)) params.set('search', search);
    const stage = document.getElementById('pipeline-stage-filter')?.value;
    if (stage && (viewType === 'table' || isDeleted)) params.set('stage', stage);

    htmx.ajax('GET', `/pipeline?${params.toString()}`, {
        target: '#kanban-board-container',
        swap: 'innerHTML'
    });
}

function setPipelineTabActive(isDeleted) {
    const activeTab = document.getElementById('tab-active-deals');
    const trashTab = document.getElementById('tab-trash-deals');
    const viewDeletedInput = document.getElementById('deals-view-deleted-input');
    const typeInput = document.getElementById('deals-view-type-input');
    const searchFilterRow = document.getElementById('deals-search-filter-row');

    if (viewDeletedInput) viewDeletedInput.value = isDeleted ? 'true' : 'false';
    if (isDeleted && typeInput) typeInput.value = 'table';

    if (searchFilterRow) {
        if (isDeleted || (typeInput && typeInput.value === 'table')) {
            searchFilterRow.classList.remove('hidden');
        } else {
            searchFilterRow.classList.add('hidden');
        }
    }

    if (activeTab && trashTab) {
        if (isDeleted) {
            activeTab.className = 'tab tab-sm sm:tab-md gap-2 rounded-lg text-base-content/70 hover:text-base-content';
            trashTab.className = 'tab tab-sm sm:tab-md gap-2 rounded-lg tab-active font-bold text-white bg-error';
        } else {
            activeTab.className = 'tab tab-sm sm:tab-md gap-2 rounded-lg tab-active font-bold text-primary-content bg-primary';
            trashTab.className = 'tab tab-sm sm:tab-md gap-2 rounded-lg text-base-content/70 hover:text-base-content';
        }
    }

    const kanbanBtn = document.getElementById('view-kanban-btn');
    const tableBtn = document.getElementById('view-table-btn');
    if (kanbanBtn && tableBtn) {
        if (isDeleted) {
            tableBtn.className = 'join-item btn btn-xs sm:btn-sm gap-1.5 btn-active btn-neutral';
            kanbanBtn.className = 'join-item btn btn-xs sm:btn-sm gap-1.5 btn-ghost text-base-content/60';
        }
    }

    clearAllDealsSelections();
}

// --- إدارة التحديد والإجراءات الجماعية لجدول الصفقات ---
var selectedDealIds = window.selectedDealIds || new Set();

function toggleSelectAllDeals(checked) {
    const checkboxes = document.querySelectorAll('.deal-row-checkbox');
    checkboxes.forEach(cb => {
        cb.checked = checked;
        if (checked) {
            selectedDealIds.add(cb.value);
        } else {
            selectedDealIds.delete(cb.value);
        }
    });
    updateDealsBulkBar();
}

function updateDealsBulkActionState() {
    selectedDealIds.clear();
    const checkboxes = document.querySelectorAll('.deal-row-checkbox:checked');
    checkboxes.forEach(cb => selectedDealIds.add(cb.value));

    const allCheckboxes = document.querySelectorAll('.deal-row-checkbox');
    const selectAll = document.getElementById('select-all-deals');
    if (selectAll && allCheckboxes.length > 0) {
        selectAll.checked = checkboxes.length === allCheckboxes.length;
    }
    updateDealsBulkBar();
}

function updateDealsBulkBar() {
    const bar = document.getElementById('deals-bulk-action-bar');
    const countEl = document.getElementById('deals-selected-count');
    const count = selectedDealIds.size;
    if (countEl) countEl.textContent = count;
    if (bar) {
        if (count > 0) {
            bar.classList.remove('hidden');
        } else {
            bar.classList.add('hidden');
        }
    }
}

function clearAllDealsSelections() {
    selectedDealIds.clear();
    const checkboxes = document.querySelectorAll('.deal-row-checkbox');
    checkboxes.forEach(cb => { cb.checked = false; });
    const selectAll = document.getElementById('select-all-deals');
    if (selectAll) selectAll.checked = false;
    updateDealsBulkBar();
}

function executeDealsBulkStage() {
    const stageSelect = document.getElementById('deals-bulk-stage-select');
    const newStage = stageSelect ? stageSelect.value : '';
    if (!newStage) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'يرجى اختيار المرحلة المراد تطبيقها أولاً', type: 'warning' }
        }));
        return;
    }
    if (selectedDealIds.size === 0) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'لم يتم تحديد أي صفقات', type: 'warning' }
        }));
        return;
    }

    const formData = new FormData();
    selectedDealIds.forEach(id => formData.append('deal_ids', id));
    formData.append('stage', newStage);

    fetch('/pipeline/bulk/stage', {
        method: 'POST',
        headers: { 'HX-Request': 'true' },
        body: formData
    }).then(res => {
        if (res.ok) {
            clearAllDealsSelections();
            htmx.trigger(document.body, 'dealSaved');
        } else {
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: 'تعذر تحديث الصفقات المحددة', type: 'error' }
            }));
        }
    }).catch(err => {
        console.error('Bulk stage error:', err);
    });
}

function executeDealsBulkDelete() {
    if (selectedDealIds.size === 0) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'لم يتم تحديد أي صفقات', type: 'warning' }
        }));
        return;
    }
    const confirmMsg = `هل أنت متأكد من نقل ${selectedDealIds.size} صفقات إلى سلة المحذوفات؟`;
    window.showConfirmDialog(confirmMsg, function () {
        const formData = new FormData();
        selectedDealIds.forEach(id => formData.append('deal_ids', id));

        fetch('/pipeline/bulk/delete', {
            method: 'POST',
            headers: { 'HX-Request': 'true' },
            body: formData
        }).then(res => {
            if (res.ok) {
                clearAllDealsSelections();
                htmx.trigger(document.body, 'dealSaved');
            } else {
                document.dispatchEvent(new CustomEvent('showToast', {
                    detail: { message: 'تعذر حذف الصفقات المحددة', type: 'error' }
                }));
            }
        }).catch(err => {
            console.error('Bulk delete error:', err);
        });
    });
}

// تهيئة مكتبة SortableJS لأعمدة الكانبان مع دعم اللمس والـ Optimistic UI Rollback
function initKanbanSortable() {
    if (typeof Sortable === 'undefined') return;

    const columns = document.querySelectorAll('.kanban-sortable-column');
    if (!columns || columns.length === 0) return;

    columns.forEach(column => {
        // تجنب تسجيل مستمعات مكررة للعمود
        if (column._sortableInstance) {
            column._sortableInstance.destroy();
        }

        column._sortableInstance = new Sortable(column, {
            group: 'nexus-deals-kanban',
            animation: 150,
            ghostClass: 'sortable-ghost',
            dragClass: 'sortable-drag',
            chosenClass: 'sortable-chosen',
            delay: 80, // منع السحب بالخطأ عند النقر السريع على الشاشات اللمسية
            delayOnTouchOnly: true,
            filter: 'select, button, input, .no-drag',
            preventOnFilter: false,

            onStart: function (evt) {
                window.isDraggingCard = true;
                document.body.classList.add('kanban-dragging-active');
            },

            onEnd: function (evt) {
                window.isDraggingCard = false;
                document.body.classList.remove('kanban-dragging-active');
                const item = evt.item;
                const dealId = item.dataset.dealId;
                const fromStage = evt.from.dataset.stageId;
                const toStage = evt.to.dataset.stageId;
                const newIndex = evt.newIndex;
                const oldIndex = evt.oldIndex;

                // إذا لم تتغير المرحلة ولا الترتيب، لا حاجة لإرسال طلب للسيرفر
                if (fromStage === toStage && oldIndex === newIndex) return;

                if (!dealId || !toStage) return;

                // إذا تم السحب إلى عمود LOST، نعترض الحدث ونفتح نافذة سبب الخسارة التفاعلية فوراً
                if (toStage === 'lost' && fromStage !== 'lost') {
                    if (evt.from && evt.from.children) {
                        if (oldIndex < evt.from.children.length) {
                            evt.from.insertBefore(item, evt.from.children[oldIndex]);
                        } else {
                            evt.from.appendChild(item);
                        }
                    }
                    openLostReasonModal(dealId, fromStage, newIndex);
                    return;
                }

                const formData = new FormData();
                formData.append('from_stage', fromStage);
                formData.append('to_stage', toStage);
                formData.append('position', newIndex);

                fetch(`/pipeline/deals/${dealId}/move`, {
                    method: 'PATCH',
                    headers: {
                        'HX-Request': 'true'
                    },
                    body: formData
                })
                .then(async response => {
                    if (response.ok) {
                        const html = await response.text();
                        if (html && html.trim()) {
                            // معالجة عناصر Out-Of-Band بشكل آمن ونظيف
                            const tempDiv = document.createElement('div');
                            tempDiv.innerHTML = html;
                            const oobElements = tempDiv.querySelectorAll('[hx-swap-oob]');
                            oobElements.forEach(el => {
                                const targetId = el.id;
                                if (targetId) {
                                    const existing = document.getElementById(targetId);
                                    if (existing) {
                                        existing.replaceWith(el);
                                    }
                                }
                            });

                            // معالجة التوست من ترويسة HX-Trigger
                            const triggerHeader = response.headers.get('HX-Trigger');
                            if (triggerHeader) {
                                try {
                                    const triggers = JSON.parse(triggerHeader);
                                    if (triggers.showToast) {
                                        document.dispatchEvent(new CustomEvent('showToast', { detail: triggers.showToast }));
                                    }
                                } catch (_) {}
                            }
                        }
                        item.dataset.stage = toStage;
                        const selectEl = item.querySelector('select[name="stage"]');
                        if (selectEl) selectEl.value = toStage;
                    } else {
                        // تراجع فوري للبطاقة عند الرفض من السيرفر (Optimistic UI Rollback)
                        if (evt.from && evt.from.children) {
                            if (oldIndex < evt.from.children.length) {
                                evt.from.insertBefore(item, evt.from.children[oldIndex]);
                            } else {
                                evt.from.appendChild(item);
                            }
                        }
                        let errorMsg = 'تعذر نقل الصفقة إلى المرحلة المحددة.';
                        try {
                            const triggerHeader = response.headers.get('HX-Trigger');
                            if (triggerHeader) {
                                const triggers = JSON.parse(triggerHeader);
                                if (triggers.showToast && triggers.showToast.message) {
                                    errorMsg = triggers.showToast.message;
                                }
                            }
                            if (errorMsg === 'تعذر نقل الصفقة إلى المرحلة المحددة.') {
                                const data = await response.json();
                                if (data && data.detail) errorMsg = data.detail;
                            }
                        } catch (_) {}
                        document.dispatchEvent(new CustomEvent('showToast', {
                            detail: { message: errorMsg, type: 'error' }
                        }));
                    }
                })
                .catch(err => {
                    console.error('Deal drag network error:', err);
                    if (evt.from && evt.from.children) {
                        if (oldIndex < evt.from.children.length) {
                            evt.from.insertBefore(item, evt.from.children[oldIndex]);
                        } else {
                            evt.from.appendChild(item);
                        }
                    }
                    document.dispatchEvent(new CustomEvent('showToast', {
                        detail: { message: 'تعذر الاتصال بالسيرفر لنقل الصفقة.', type: 'warning' }
                    }));
                });
            }
        });
    });
}

// إدارة نافذة تحديد سبب خسارة الصفقة (Lost Deal Reason Modal Controller)
var pendingLostDealData = null;

function openLostReasonModal(dealId, fromStage, position) {
    pendingLostDealData = { dealId, fromStage, position };
    const customInput = document.getElementById('custom-lost-reason-input');
    if (customInput) customInput.value = '';
    const modal = document.getElementById('lost_deal_reason_modal');
    if (modal && typeof modal.showModal === 'function') {
        modal.showModal();
    }
}

function cancelLostReasonModal() {
    pendingLostDealData = null;
    const modal = document.getElementById('lost_deal_reason_modal');
    if (modal && typeof modal.close === 'function') {
        modal.close();
    }
}

function selectLostReason(reason) {
    if (!pendingLostDealData) return;
    executeLostDealMove(pendingLostDealData.dealId, pendingLostDealData.fromStage, pendingLostDealData.position, reason);
    cancelLostReasonModal();
}

function submitCustomLostReason() {
    if (!pendingLostDealData) return;
    const customInput = document.getElementById('custom-lost-reason-input');
    const reason = (customInput && customInput.value.trim()) ? customInput.value.trim() : '';
    if (!reason) {
        if (customInput) customInput.focus();
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'سبب الخسارة إجباري لإغلاق الصفقة الخاسرة (إلزامي وفق Edge Case #12).', type: 'error' }
        }));
        return;
    }
    executeLostDealMove(pendingLostDealData.dealId, pendingLostDealData.fromStage, pendingLostDealData.position, reason);
    cancelLostReasonModal();
}

function executeLostDealMove(dealId, fromStage, position, lostReason) {
    const formData = new FormData();
    formData.append('from_stage', fromStage);
    formData.append('to_stage', 'lost');
    formData.append('position', position || 0);
    if (lostReason) {
        formData.append('lost_reason', lostReason);
    }

    fetch(`/pipeline/deals/${dealId}/move`, {
        method: 'PATCH',
        headers: {
            'HX-Request': 'true'
        },
        body: formData
    })
    .then(async response => {
        if (response.ok) {
            // تحديث لوحة الكانبان لإعادة رسم البطاقات والأعمدة
            htmx.ajax('GET', '/pipeline', {
                target: '#kanban-board-container',
                swap: 'innerHTML',
                values: {
                    view_type: 'kanban',
                    view_deleted: 'false'
                }
            });
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: `تم نقل الصفقة إلى خاسرة (${lostReason})`, type: 'info' }
            }));
        } else {
            let errorMsg = 'تعذر نقل الصفقة إلى خاسرة.';
            try {
                const data = await response.json();
                if (data && data.detail) errorMsg = data.detail;
            } catch (_) {}
            document.dispatchEvent(new CustomEvent('showToast', {
                detail: { message: errorMsg, type: 'error' }
            }));
        }
    })
    .catch(err => {
        console.error('Lost deal move error:', err);
    });
}

// دالة متوافقة كاحتياط عند استخدام السحب والإفلات اليدوي
function handleCardDrop(event, targetStage) {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    const dealId = event.dataTransfer ? event.dataTransfer.getData("text/plain") : null;
    if (!dealId || !targetStage) return;

    htmx.ajax('PATCH', `/pipeline/deals/${dealId}/stage`, {
        values: { stage: targetStage },
        target: '#kanban-board-container',
        swap: 'innerHTML'
    });
}

// تشغيل SortableJS فور جاهزية الصفحة وبعد أي تبديل جزئي من HTMX
document.addEventListener("DOMContentLoaded", initKanbanSortable);
document.body.addEventListener("htmx:afterSwap", function (evt) {
    if (evt.detail.target && (evt.detail.target.id === 'kanban-board-container' || evt.detail.target.closest('#kanban-board-container'))) {
        initKanbanSortable();
    }
});
document.body.addEventListener("htmx:afterSettle", function () {
    if (!window.isDraggingCard) {
        initKanbanSortable();
    }
});
document.body.addEventListener("htmx:oobAfterSwap", function () {
    if (!window.isDraggingCard) {
        initKanbanSortable();
    }
});

// إغلاق المودال عند حفظ الصفقة أو العميل وإظهار إشعار تأكيد
document.addEventListener("dealSaved", function () {
    const modal = document.getElementById("deal_modal");
    if (modal && typeof modal.close === 'function') modal.close();
    const quickModal = document.getElementById("quick_followup_modal");
    if (quickModal && typeof quickModal.close === 'function') quickModal.close();
});

document.addEventListener("contactSaved", function () {
    const modal = document.getElementById("contact_modal");
    if (modal && typeof modal.close === 'function') modal.close();
    document.dispatchEvent(new CustomEvent("showToast", {
        detail: { message: "تم حفظ العميل وتحديث اللوحة", type: "success" }
    }));
});

// إشعار تأكيد عند النقر على زر التحديث
document.addEventListener("htmx:afterRequest", function (evt) {
    if (evt.detail.elt && evt.detail.elt.id === "btn-refresh-pipeline" && evt.detail.successful) {
        document.dispatchEvent(new CustomEvent("showToast", {
            detail: { message: "تم تحديث مسار المبيعات بنجاح", type: "info" }
        }));
    }
});

// إغلاق مودال الاستخراج الذكي وتحديث الكانبان
document.addEventListener("closeAiModal", function () {
    const modal = document.getElementById("ai_extract_modal");
    if (modal && typeof modal.close === 'function') modal.close();
    const refreshBtn = document.getElementById("btn-refresh-pipeline");
    if (refreshBtn) refreshBtn.click();
});

// الانتقال التلقائي وإتمام مهام طابور التنفيذ الموجه (Rule 4 Workqueue Auto-advance)
document.addEventListener("workqueueTaskCompleted", function (evt) {
    const detail = evt.detail;
    const dealId = detail && detail.dealId ? detail.dealId : (typeof detail === "object" && detail.id ? detail.id : null);
    if (!dealId) return;

    const currentItem = document.getElementById("queue-item-" + dealId);
    if (currentItem) {
        currentItem.classList.add("opacity-40", "pointer-events-none");
        const titleRow = currentItem.querySelector(".flex.items-start");
        if (titleRow && !currentItem.querySelector(".badge-completed-marker")) {
            const badge = document.createElement("span");
            badge.className = "badge badge-success text-white badge-xs font-bold shrink-0 badge-completed-marker";
            badge.innerText = "مكتملة";
            titleRow.appendChild(badge);
        }

        // البحث عن المهمة التالية في الطابور والانتقال التلقائي إليها
        const nextItem = currentItem.nextElementSibling;
        if (nextItem && nextItem.id && nextItem.id.startsWith("queue-item-")) {
            setTimeout(function () {
                nextItem.click();
            }, 700);
        }
    }
});
