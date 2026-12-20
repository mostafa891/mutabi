/**
 * NexusCRM — Workflows & Automation Client Controller
 */
function setWorkflowsTabActive(isTrash) {
    const activeTab = document.getElementById('tab-active-workflows');
    const trashTab = document.getElementById('tab-trash-workflows');
    const input = document.getElementById('workflows-view-deleted-input');
    if (input) input.value = isTrash ? 'true' : 'false';
    if (activeTab && trashTab) {
        const baseCls = 'tab tab-sm sm:tab-md flex-1 sm:flex-initial h-auto min-h-9 py-1.5 px-3 gap-2 rounded-xl whitespace-nowrap inline-flex items-center justify-center';
        if (isTrash) {
            activeTab.className = baseCls + ' text-base-content/70 hover:text-base-content';
            trashTab.className = baseCls + ' tab-active font-bold text-white bg-error';
        } else {
            activeTab.className = baseCls + ' tab-active font-bold text-primary-content bg-primary';
            trashTab.className = baseCls + ' text-base-content/70 hover:text-base-content';
        }
    }
}

// الاستماع لأحداث حفظ أو حذف أو استرجاع المسارات لتحديث الصفحة أو إغلاق المودال
document.addEventListener('workflowSaved', function () {
    const modal = document.getElementById('workflow_modal');
    if (modal && typeof modal.close === 'function') modal.close();
    document.dispatchEvent(new CustomEvent('showToast', {
        detail: { message: 'تم حفظ مسار العمل بنجاح', type: 'success' }
    }));
});

document.addEventListener('workflowDeleted', function () {
    document.dispatchEvent(new CustomEvent('showToast', {
        detail: { message: 'تم نقل المسار إلى سلة المحذوفات', type: 'info' }
    }));
});

document.addEventListener('workflowRestored', function () {
    document.dispatchEvent(new CustomEvent('showToast', {
        detail: { message: 'تم استرجاع المسار بنجاح إلى القائمة النشطة', type: 'success' }
    }));
});

// إدارة تأكيد الحذف عبر النافذة المنبثقة بدلاً من hx-confirm
let workflowToDeleteId = null;

function promptDeleteWorkflow(id, name) {
    workflowToDeleteId = id;
    const nameEl = document.getElementById('delete-workflow-name');
    if (nameEl) nameEl.textContent = name ? `"${name}"` : '';
    const modal = document.getElementById('delete_workflow_modal');
    if (modal && typeof modal.showModal === 'function') {
        modal.showModal();
    }
}

function confirmDeleteWorkflow() {
    if (!workflowToDeleteId) return;
    const deleteId = workflowToDeleteId;
    htmx.ajax('DELETE', `/workflows/${deleteId}`, {
        swap: 'none'
    }).then(() => {
        const modal = document.getElementById('delete_workflow_modal');
        if (modal && typeof modal.close === 'function') modal.close();
        workflowToDeleteId = null;
    }).catch(err => {
        console.error('Failed to delete workflow:', err);
    });
}
