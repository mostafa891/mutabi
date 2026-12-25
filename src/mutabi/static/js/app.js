/**
 * Mutabi — Global Application Core Controller
 * يتولى الوظائف العامة للموقع: إشعارات التوست، النسخ للحافظة، الحقول المخصصة، وتهيئة HTMX
 */

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function sanitizeSafeUrl(url) {
    if (!url || typeof url !== 'string') return '#';
    const trimmed = url.trim();
    if (trimmed.startsWith('/') && !trimmed.startsWith('//')) return trimmed;
    if (/^https?:\/\//i.test(trimmed)) return trimmed;
    return '#';
}

// حماية سيادية شاملة ضد النقر المزدوج (Global Double-Submit & Rapid Clicks Guard)
document.addEventListener('htmx:beforeRequest', function (evt) {
    const target = evt.detail.elt;
    if (!target) return;

    if (target.tagName === 'FORM') {
        const submitBtns = target.querySelectorAll('button[type="submit"], input[type="submit"]');
        submitBtns.forEach(btn => {
            btn.dataset.wasDisabled = btn.disabled;
            btn.disabled = true;
            btn.classList.add('pointer-events-none', 'opacity-60');
        });
    } else if (target.matches('button, a.btn, input[type="submit"]')) {
        target.dataset.wasDisabled = target.disabled;
        target.disabled = true;
        target.classList.add('pointer-events-none', 'opacity-60');
    }
});

document.addEventListener('htmx:afterRequest', function (evt) {
    const target = evt.detail.elt;
    if (!target) return;

    if (target.tagName === 'FORM') {
        const submitBtns = target.querySelectorAll('button[type="submit"], input[type="submit"]');
        submitBtns.forEach(btn => {
            if (btn.dataset.wasDisabled !== 'true') {
                btn.disabled = false;
            }
            btn.classList.remove('pointer-events-none', 'opacity-60');
            delete btn.dataset.wasDisabled;
        });
    } else if (target.matches('button, a.btn, input[type="submit"]')) {
        if (target.dataset.wasDisabled !== 'true') {
            target.disabled = false;
        }
        target.classList.remove('pointer-events-none', 'opacity-60');
        delete target.dataset.wasDisabled;
    }
});

// معالجة استبدال أخطاء التحقق ومعدل الطلبات (400, 422, 429) لردود HTML فقط عبر HTMX
// والسماح أيضاً لردود الأخطاء المخصصة داخل نوافذ الذكاء الاصطناعي (403, 500) بالاستبدال النظيف
document.addEventListener('htmx:beforeOnLoad', function (evt) {
    const status = evt.detail.xhr.status;
    const contentType = (evt.detail.xhr.getResponseHeader('Content-Type') || '').toLowerCase();
    const targetId = evt.detail.target && evt.detail.target.id ? evt.detail.target.id : '';
    const isAiModalTarget = targetId === 'ai-modal-body' || targetId === 'ai-modal-feedback';
    if (contentType.includes('text/html') && (status === 400 || status === 422 || status === 429 || (isAiModalTarget && (status === 403 || status === 500)))) {
        evt.detail.shouldSwap = true;
        evt.detail.isError = false;
    }
});

// التقاط الأخطاء الصامتة (Rate Limit 429, 403 Forbidden, 409 Conflict, 500 Server Error) وعرضها مرئياً كإشعارات توست
document.addEventListener('htmx:responseError', function (evt) {
    const xhr = evt.detail.xhr;
    let message = 'حدث خطأ غير متوقع أثناء معالجة الطلب.';
    let type = 'error';

    // فحص ترويسة التوست المخصصة أولاً إذا أرسلها الخادم
    const triggerHeader = xhr.getResponseHeader('HX-Trigger');
    if (triggerHeader) {
        try {
            const trg = JSON.parse(triggerHeader);
            if (trg.showToast && trg.showToast.message) {
                message = trg.showToast.message;
                type = trg.showToast.type || type;
                document.dispatchEvent(new CustomEvent('showToast', {
                    detail: { message: message, type: type }
                }));
                return;
            }
        } catch (_) { }
    }

    if (xhr.status === 409) {
        message = 'تم تعديل هذا السجل بواسطة مستخدم آخر للتو، يرجى تحديث الصفحة لتفادي تعارض البيانات.';
        type = 'warning';
    } else if (xhr.status === 422) {
        message = 'بيانات غير صالحة أو قيود حالة غير مسموح بتجاوزها.';
        type = 'warning';
    } else if (xhr.status === 429) {
        message = 'تم تجاوز الحد المسموح من الطلبات السريعة! يرجى الانتظار بضع ثوانٍ قبل المحاولة.';
        type = 'warning';
    } else if (xhr.status === 403) {
        message = 'عذراً، ليس لديك الصلاحيات الكافية لتنفيذ هذا الإجراء.';
        type = 'error';
    } else if (xhr.status === 404) {
        message = 'العنصر أو الصفحة المطلوبة غير موجودة.';
        type = 'warning';
    } else if (xhr.status === 500) {
        message = 'حدث خطأ داخلي في الخادم. تم تسجيل الخطأ للمتابعة.';
        type = 'error';
    }

    try {
        const data = JSON.parse(xhr.responseText);
        if (data && data.detail) {
            if (typeof data.detail === 'string') {
                message = data.detail;
            } else if (Array.isArray(data.detail)) {
                message = data.detail.map(d => d.msg || (typeof d === 'string' ? d : '')).filter(Boolean).join(' • ') || message;
            }
        }
    } catch (_) { }

    document.dispatchEvent(new CustomEvent('showToast', {
        detail: { message: message, type: type }
    }));
});

// التقاط أخطاء انقطاع شبكة الاتصال في HTMX
document.addEventListener('htmx:sendError', function () {
    document.dispatchEvent(new CustomEvent('showToast', {
        detail: { message: 'تعذر الاتصال بالخادم، يرجى التحقق من اتصالك بالإنترنت.', type: 'error' }
    }));
});

// اعتراض حوارات التأكيد التلقائية (window.confirm) في HTMX واستبدالها بنوافذ DaisyUI راقية
window.showConfirmDialog = function (message, onConfirm) {
    const modal = document.getElementById('global_confirm_modal');
    const msgEl = document.getElementById('global-confirm-msg');
    const confirmBtn = document.getElementById('global-confirm-ok-btn');
    if (modal && msgEl && confirmBtn) {
        msgEl.textContent = message;
        const newBtn = confirmBtn.cloneNode(true);
        confirmBtn.parentNode.replaceChild(newBtn, confirmBtn);
        newBtn.addEventListener('click', function () {
            modal.close();
            if (typeof onConfirm === 'function') onConfirm();
        });
        modal.showModal();
    } else {
        if (typeof onConfirm === 'function') onConfirm();
    }
};

document.addEventListener('htmx:confirm', function (evt) {
    if (evt.detail.question) {
        evt.preventDefault();
        window.showConfirmDialog(evt.detail.question, function () {
            evt.detail.issueRequest(true);
        });
    }
});

// استقبال وعرض إشعارات النظام التفاعلية (Toasts) مع حماية تامة من ثغرات XSS
document.addEventListener('showToast', function (evt) {
    const data = evt.detail;
    const container = document.getElementById('toast-container');
    if (!container) return;

    const toast = document.createElement('div');
    const safeType = ['info', 'success', 'warning', 'error'].includes(data.type) ? data.type : 'info';
    const highContrastToast = safeType === 'success'
        ? 'bg-emerald-950/95 text-emerald-100 border-emerald-400/50 font-bold'
        : (safeType === 'warning' ? 'bg-amber-950/95 text-amber-100 border-amber-400/50 font-bold' : 'border-base-content/15');
    toast.className = `alert alert-${safeType} ${highContrastToast} shadow-2xl text-xs sm:text-sm py-3 px-4 rounded-2xl flex items-center justify-between border pointer-events-auto transition-all duration-300`;

    const contentDiv = document.createElement('div');
    contentDiv.className = 'flex items-center gap-2';

    // استخدام textContent حصرياً لحماية رسائل التوست من أي حقن نصوص برمجية (XSS Immunity)
    const msgSpan = document.createElement('span');
    msgSpan.textContent = String(data.message || '');
    contentDiv.appendChild(msgSpan);
    toast.appendChild(contentDiv);

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'btn btn-ghost btn-xs btn-circle ml-2';
    closeBtn.title = 'إغلاق';
    closeBtn.innerHTML = `
        <svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
        </svg>
    `;
    closeBtn.addEventListener('click', function () {
        toast.remove();
    });
    toast.appendChild(closeBtn);

    container.appendChild(toast);

    setTimeout(() => {
        toast.classList.add('opacity-0', 'transition-opacity', 'duration-500');
        setTimeout(() => toast.remove(), 500);
    }, 6000);
});

// دالة نسخ النصوص للحافظة مع إشعار توست ناعم
function copyToClipboard(text, label) {
    if (!text) return;
    navigator.clipboard.writeText(text).then(() => {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: `تم نسخ ${label || 'النص'} بنجاح: ${text}`, type: 'success' }
        }));
    }).catch(() => {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'تعذر النسخ التلقائي', type: 'error' }
        }));
    });
}
window.copyToClipboard = copyToClipboard;

// تفويض النقر لنسخ النصوص للحافظة بدون كتابة سكربتات مضمنة في القوالب
document.addEventListener('click', function (e) {
    const copyBtn = e.target.closest('[data-copy-text]');
    if (copyBtn) {
        e.stopPropagation();
        const text = copyBtn.getAttribute('data-copy-text');
        const label = copyBtn.getAttribute('data-copy-label') || 'النص';
        copyToClipboard(text, label);
    }

    // فتح النوافذ المنبثقة عبر سمات البيانات (Data Attribute Modal Trigger)
    const modalTrigger = e.target.closest('[data-open-modal]');
    if (modalTrigger) {
        const modalId = modalTrigger.getAttribute('data-open-modal');
        const modal = document.getElementById(modalId);
        if (modal && typeof modal.showModal === 'function') {
            modal.showModal();
        }
    }
});

// حماية المسودات من الضياع عند النقر غير المقصود على خلفية النوافذ المنبثقة (Draft Loss Protection)
(function initFormDraftProtection() {
    const STORAGE_PREFIX = 'mutabi_draft_';
    const SENSITIVE_NAME_RE = /password|passwd|secret|token|otp|totp|csrf/i;

    function getFormKey(form) {
        return STORAGE_PREFIX + window.location.pathname + '_' + (form.id || form.getAttribute('action') || 'form');
    }

    function isSensitiveSingleElement(el) {
        if (!el || !el.tagName) return false;
        const type = String(el.type || '').toLowerCase();
        return type === 'password' || type === 'hidden' || type === 'file';
    }

    function isSensitiveField(field, name) {
        if (!field || SENSITIVE_NAME_RE.test(String(name || ''))) return true;
        if (!field.tagName && typeof field.length === 'number') {
            return Array.from(field).some(isSensitiveSingleElement);
        }
        return isSensitiveSingleElement(field);
    }

    function restoreDraft(form) {
        const key = getFormKey(form);
        const savedDraft = sessionStorage.getItem(key);
        if (savedDraft) {
            try {
                const parsed = JSON.parse(savedDraft);
                Object.entries(parsed).forEach(([name, val]) => {
                    const field = form.elements ? form.elements.namedItem(name) : null;
                    if (
                        field &&
                        field.tagName &&
                        !isSensitiveField(field, name) &&
                        val &&
                        !field.value
                    ) {
                        field.value = val;
                    }
                });
            } catch (_) {
                sessionStorage.removeItem(key);
            }
        }
    }

    function bindDraftListener(form) {
        if (!form || form.dataset.draftBound === 'true') return;
        form.dataset.draftBound = 'true';
        restoreDraft(form);

        form.addEventListener('input', () => {
            const currentData = {};
            new FormData(form).forEach((value, name) => {
                const field = form.elements ? form.elements.namedItem(name) : null;
                if (typeof value === 'string' && !isSensitiveField(field, name)) {
                    currentData[name] = value;
                }
            });
            sessionStorage.setItem(getFormKey(form), JSON.stringify(currentData));
        });
    }

    // استرجاع المسودات تلقائياً عند فتح النموذج
    document.querySelectorAll('form[data-preserve-draft="true"], dialog form, #ticket-reply-form').forEach(bindDraftListener);

    // استرجاع المسودات عند تحميل عناصر جديدة بواسطة HTMX
    document.addEventListener('htmx:afterSwap', function (e) {
        const forms = (e.detail && e.detail.target && e.detail.target.querySelectorAll) ? e.detail.target.querySelectorAll('form[data-preserve-draft="true"], dialog form, #ticket-reply-form') : [];
        forms.forEach(bindDraftListener);
    });

    // مسح المسودة عند نجاح الحفظ الفعلي
    window.clearFormDraftOnSuccess = function (formElement) {
        if (formElement) {
            sessionStorage.removeItem(getFormKey(formElement));
        }
    };
})();

document.addEventListener('click', function (e) {
    const backdropBtn = e.target.closest('.modal-backdrop button, .modal-backdrop');
    if (!backdropBtn) return;

    const dialog = backdropBtn.closest('dialog');
    if (!dialog || !dialog.open) return;

    const inputs = dialog.querySelectorAll('textarea, input[type="text"], input[type="email"], input[type="tel"]');
    let isDirty = false;
    for (const inp of inputs) {
        if (inp.name === 'content' || inp.name === 'notes' || inp.name === 'description') {
            if (inp.value && inp.value.trim().length > 5) {
                isDirty = true;
                break;
            }
        }
    }

    if (isDirty) {
        e.preventDefault();
        e.stopPropagation();
        window.showConfirmDialog(
            'لديك نصوص ومسودات غير محفوظة في هذه النافذة، هل أنت متأكد من الإغلاق وفقدان التعديلات؟',
            function () {
                dialog.close();
            }
        );
    }
}, true);

// دالة ديناميكية لإضافة حقول مخصصة (Custom Fields) في نماذج العملاء
function addCustomFieldRow(key = '', val = '') {
    const container = document.getElementById('custom-fields-container');
    if (!container) return;
    const hint = document.getElementById('cf-empty-hint');
    if (hint) hint.classList.add('hidden');

    const row = document.createElement('div');
    row.className = 'flex items-center gap-2 custom-field-row';
    row.innerHTML = `
        <input type="text" name="cf_key" value="" placeholder="اسم الحقل (مثال: الميزانية)" class="input input-sm input-bordered w-1/2 rounded-xl text-xs" />
        <input type="text" name="cf_value" value="" placeholder="القيمة (مثال: 50,000 ريال)" class="input input-sm input-bordered w-1/2 rounded-xl text-xs" />
        <button type="button" class="btn btn-square btn-ghost btn-xs text-error hover:bg-error/10" onclick="this.closest('.custom-field-row').remove()">
            <svg xmlns="http://www.w3.org/2000/svg" class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
            </svg>
        </button>
    `;
    const keyInput = row.querySelector('input[name="cf_key"]');
    if (keyInput) keyInput.value = String(key ?? '');
    const valInput = row.querySelector('input[name="cf_value"]');
    if (valInput) valInput.value = String(val ?? '');
    container.appendChild(row);
}

// دالة ديناميكية لإضافة حقول مخصصة في نافذة إضافة الصفقات
function addDealCustomFieldRow(key = '', val = '') {
    const container = document.getElementById('deal-custom-fields-container');
    if (!container) return;

    const row = document.createElement('div');
    row.className = 'flex items-center gap-2 custom-field-row';
    row.innerHTML = `
        <input type="text" name="cf_key" value="" placeholder="اسم الحقل (مثال: طريقة الدفع)" class="input input-sm input-bordered w-1/2 rounded-xl text-xs" />
        <input type="text" name="cf_value" value="" placeholder="القيمة (مثال: دفعتين)" class="input input-sm input-bordered w-1/2 rounded-xl text-xs" />
        <button type="button" class="btn btn-square btn-ghost btn-xs text-error hover:bg-error/10" onclick="this.closest('.custom-field-row').remove()">
            <svg xmlns="http://www.w3.org/2000/svg" class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
            </svg>
        </button>
    `;
    const keyInput = row.querySelector('input[name="cf_key"]');
    if (keyInput) keyInput.value = String(key ?? '');
    const valInput = row.querySelector('input[name="cf_value"]');
    if (valInput) valInput.value = String(val ?? '');
    container.appendChild(row);
}

// إغلاق النوافذ المنبثقة التفاعلية وإظهار إشعارات التوست عند إتمام العمليات
document.addEventListener('closeModal', () => {
    document.querySelectorAll('dialog[open]').forEach(d => d.close());
});

document.addEventListener('memberSaved', () => {
    const modal = document.getElementById('team_modal');
    if (modal && modal.open) modal.close();
});

// =========================================================================
// إدارة الوضع النهاري / الليلي الموحد (Theme Controller)
// =========================================================================
function initTheme() {
    const savedTheme = localStorage.getItem('nexus-theme') || 'mutabi-light';
    applyTheme(savedTheme, false);
}

function applyTheme(theme, notify = true) {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('nexus-theme', theme);

    const sunIcon = document.getElementById('theme-sun-icon');
    const moonIcon = document.getElementById('theme-moon-icon');
    if (sunIcon && moonIcon) {
        if (theme === 'mutabi-dark') {
            sunIcon.classList.remove('hidden');
            moonIcon.classList.add('hidden');
        } else {
            sunIcon.classList.add('hidden');
            moonIcon.classList.remove('hidden');
        }
    }

    if (notify) {
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: {
                message: theme === 'mutabi-dark' ? 'تم تفعيل الوضع الليلي' : 'تم تفعيل الوضع النهاري',
                type: 'info'
            }
        }));
    }
}

function toggleTheme() {
    const currentTheme = document.documentElement.getAttribute('data-theme') || 'mutabi-light';
    const nextTheme = currentTheme === 'mutabi-dark' ? 'mutabi-light' : 'mutabi-dark';
    applyTheme(nextTheme, true);
}

// تهيئة أيقونة الثيم فور جاهزية الصفحة
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initTheme);
} else {
    initTheme();
}

// دوال إدارة تبديل العرض والفلترة في صفحة الفريق
function setTeamRoleFilter(role) {
    const roleInput = document.getElementById('team-role-filter');
    if (roleInput) roleInput.value = role;
    document.querySelectorAll('.team-role-tab').forEach(tab => {
        if (tab.dataset.role === role) {
            tab.classList.add('tab-active', 'font-bold');
            if (role === 'audit') {
                tab.classList.add('bg-error', 'text-white');
            } else {
                tab.classList.add('bg-primary', 'text-primary-content');
            }
        } else {
            tab.classList.remove('tab-active', 'font-bold', 'bg-primary', 'text-primary-content', 'bg-error', 'text-white');
        }
    });
}

function setTeamViewMode(mode) {
    const viewInput = document.getElementById('team-view-mode-input');
    if (viewInput) viewInput.value = mode;
    const tableBtn = document.getElementById('team-view-table-btn');
    const cardsBtn = document.getElementById('team-view-cards-btn');
    if (tableBtn && cardsBtn) {
        if (mode === 'cards') {
            cardsBtn.classList.add('btn-active', 'btn-neutral');
            cardsBtn.classList.remove('btn-ghost', 'text-base-content/60');
            tableBtn.classList.remove('btn-active', 'btn-neutral');
            tableBtn.classList.add('btn-ghost', 'text-base-content/60');
        } else {
            tableBtn.classList.add('btn-active', 'btn-neutral');
            tableBtn.classList.remove('btn-ghost', 'text-base-content/60');
            cardsBtn.classList.remove('btn-active', 'btn-neutral');
            cardsBtn.classList.add('btn-ghost', 'text-base-content/60');
        }
    }
}

// نافذة تأكيد تجميد وتنشيط الموظف بدون نوافذ المتصفح البدائية
let pendingToggleMember = null;

function promptToggleMemberStatus(
    userId,
    memberName,
    isActive,
    viewMode,
    dealsCount = 0,
    dealsValue = 0,
    ticketsCount = 0
) {
    pendingToggleMember = { userId, viewMode };
    const nameEl = document.getElementById('toggle-status-name');
    const promptEl = document.getElementById('toggle-status-prompt');
    const titleEl = document.getElementById('toggle-status-title');
    const descEl = document.getElementById('toggle-status-desc');
    const btnEl = document.getElementById('confirm-toggle-status-btn');
    const summaryEl = document.getElementById('toggle-status-handover-summary');
    const reassignWrapper = document.getElementById('toggle-status-reassign-wrapper');
    const reassignSelect = document.getElementById('toggle-status-reassign-select');
    const errorEl = document.getElementById('toggle-status-error');

    if (nameEl) nameEl.textContent = memberName ? `"${memberName}"` : '';
    if (promptEl) promptEl.textContent = isActive ? 'هل أنت متأكد من رغبتك في تجميد وتعطيل حساب' : 'هل أنت متأكد من رغبتك في إعادة تنشيط حساب';
    if (titleEl) titleEl.textContent = isActive ? 'تعطيل حساب موظف' : 'تفعيل حساب موظف';
    if (descEl) descEl.textContent = isActive ? 'لن يتمكن الموظف من تسجيل الدخول للنظام حتى يعاد تفعيله.' : 'سيتمكن الموظف من تسجيل الدخول واستئناف مهامه فوراً.';
    if (summaryEl) {
        const dCnt = Number(dealsCount || 0);
        const dVal = Math.round(Number(dealsValue || 0));
        const tCnt = Number(ticketsCount || 0);
        if (isActive && (dCnt > 0 || tCnt > 0)) {
            const dealsLabel = dCnt === 1 ? 'صفقة واحدة' : (dCnt === 2 ? 'صفقتان' : `${dCnt} صفقات`);
            const formattedVal = dVal.toLocaleString('en-US');
            let summaryText = `سيتم نقل ${dealsLabel} (${formattedVal} ر.س)`;
            if (tCnt > 0) {
                const tLabel = tCnt === 1 ? 'وتذكرة واحدة' : `و${tCnt} تذاكر`;
                summaryText += ` ${tLabel}`;
            }
            summaryText += ' إلى الموظف البديل:';
            summaryEl.textContent = summaryText;
            summaryEl.classList.remove('hidden');
        } else {
            summaryEl.textContent = '';
            summaryEl.classList.add('hidden');
        }
    }
    if (btnEl) {
        btnEl.disabled = false;
        btnEl.className = isActive ? 'btn btn-error text-error-content rounded-xl shadow-sm' : 'btn btn-success text-success-content rounded-xl shadow-sm';
        btnEl.textContent = isActive ? 'تأكيد التعطيل' : 'تأكيد التفعيل';
    }
    if (errorEl) {
        errorEl.textContent = '';
        errorEl.classList.add('hidden');
    }
    if (reassignWrapper) {
        reassignWrapper.classList.toggle('hidden', !isActive);
    }
    if (reassignSelect) {
        reassignSelect.value = '';
        Array.from(reassignSelect.options).forEach(opt => {
            const isSelf = opt.value && String(opt.value) === String(userId);
            opt.hidden = isSelf;
            opt.disabled = isSelf;
        });
    }

    const modal = document.getElementById('toggle_status_modal');
    if (modal && typeof modal.showModal === 'function') {
        modal.showModal();
    }
}

async function confirmToggleMemberStatus() {
    if (!pendingToggleMember) return;
    const { userId, viewMode } = pendingToggleMember;
    const targetSelector = viewMode === 'cards' ? `#member-card-${userId}` : `#member-row-${userId}`;
    const btnEl = document.getElementById('confirm-toggle-status-btn');
    const reassignSelect = document.getElementById('toggle-status-reassign-select');
    const errorEl = document.getElementById('toggle-status-error');

    if (errorEl) {
        errorEl.textContent = '';
        errorEl.classList.add('hidden');
    }
    if (btnEl) btnEl.disabled = true;

    try {
        const formData = new FormData();
        if (reassignSelect && reassignSelect.value) {
            formData.append('reassign_to_user_id', reassignSelect.value);
        }

        const resp = await fetch(`/team/${userId}/toggle-status?view_mode=${encodeURIComponent(viewMode)}`, {
            method: 'POST',
            headers: { 'HX-Request': 'true' },
            body: formData,
        });

        if (resp.ok) {
            const html = await resp.text();
            const targetEl = document.querySelector(targetSelector);
            if (targetEl && html) {
                const tpl = document.createElement('template');
                tpl.innerHTML = html.trim();
                const newEl = tpl.content.firstElementChild;
                if (newEl) {
                    targetEl.replaceWith(newEl);
                    if (window.htmx) window.htmx.process(newEl);
                }
            }
            const triggerHeader = resp.headers.get('HX-Trigger');
            if (triggerHeader) {
                try {
                    const trg = JSON.parse(triggerHeader);
                    if (trg.teamKpis) {
                        const kActive = document.getElementById('team-kpi-active');
                        const kTotal = document.getElementById('team-kpi-total');
                        const kAgents = document.getElementById('team-kpi-agents');
                        const kAdmins = document.getElementById('team-kpi-admins');
                        if (kActive && trg.teamKpis.active_count !== undefined) kActive.textContent = trg.teamKpis.active_count;
                        if (kTotal && trg.teamKpis.total_count !== undefined) kTotal.textContent = trg.teamKpis.total_count;
                        if (kAgents && trg.teamKpis.agents_count !== undefined) kAgents.textContent = trg.teamKpis.agents_count;
                        if (kAdmins && trg.teamKpis.admins_count !== undefined) kAdmins.textContent = trg.teamKpis.admins_count;
                    }
                    if (trg.memberSaved) {
                        document.body.dispatchEvent(new CustomEvent('memberSaved'));
                    }
                    if (trg.showToast && trg.showToast.message) {
                        document.dispatchEvent(new CustomEvent('showToast', {
                            detail: { message: trg.showToast.message, type: trg.showToast.type || 'success' }
                        }));
                    }
                } catch (_) { }
            }
            const modal = document.getElementById('toggle_status_modal');
            if (modal && typeof modal.close === 'function') modal.close();
            pendingToggleMember = null;
        } else {
            let errMsg = 'تعذر تحديث حالة الموظف؛ يرجى اختيار موظف بديل لنقل العهدة والمحاولة مجدداً.';
            try {
                const data = await resp.json();
                if (data && data.detail) {
                    errMsg = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
                }
            } catch (_) { }
            if (errorEl) {
                errorEl.textContent = errMsg;
                errorEl.classList.remove('hidden');
            }
            if (reassignSelect) reassignSelect.focus();
        }
    } catch (err) {
        console.error('Failed to toggle member status:', err);
        if (errorEl) {
            errorEl.textContent = 'تعذر الاتصال بالخادم. يرجى المحاولة مرة أخرى.';
            errorEl.classList.remove('hidden');
        }
    } finally {
        if (btnEl) btnEl.disabled = false;
    }
}

// ==========================================
// Nexus Copilot — Non-Blocking Flyout Controller
// يسمح بالتفاعل الكامل مع النظام والشات مفتوح دون حجب الشاشة
// ==========================================
window.toggleCopilot = function (contactId, ticketId) {
    const flyout = document.getElementById('copilot-flyout');
    if (!flyout) return;

    const isHidden = flyout.classList.contains('hidden') || flyout.style.display === 'none';
    if (!isHidden && !contactId && !ticketId) {
        window.closeCopilot();
    } else {
        window.openCopilot(contactId, ticketId);
    }
};

window.openCopilot = function (contactId, ticketId) {
    const flyout = document.getElementById('copilot-flyout');
    const container = document.getElementById('copilot-flyout-content');
    if (!flyout) return;

    flyout.classList.remove('hidden');
    flyout.classList.add('flex');
    sessionStorage.setItem('nexus_copilot_open', 'true');

    // التحقق مما إذا كانت المحادثة محملة بالفعل بنفس السياق لمنع مسح الرسائل القديمة
    const messagesEl = document.getElementById('copilot-messages');
    const lastContextKey = flyout.dataset.lastContextKey || '';
    const currentContextKey = `${contactId || ''}:${ticketId || ''}`;

    if (messagesEl && lastContextKey === currentContextKey) {
        return;
    }

    flyout.dataset.lastContextKey = currentContextKey;

    let url = '/ai/copilot/drawer';
    const params = [];
    if (contactId) params.push(`contact_id=${encodeURIComponent(contactId)}`);
    if (ticketId) params.push(`ticket_id=${encodeURIComponent(ticketId)}`);
    if (params.length) url += `?${params.join('&')}`;

    if (container && typeof htmx !== 'undefined') {
        htmx.ajax('GET', url, {
            target: '#copilot-flyout-content',
            swap: 'innerHTML'
        }).catch(() => {
            delete flyout.dataset.lastContextKey;
        });
    }
};

window.askCopilotPrompt = function (promptText) {
    const cleanPrompt = (promptText || '').trim();
    if (!cleanPrompt) return;
    window.openCopilot();

    let attempts = 0;
    const trySubmit = () => {
        const input = document.getElementById('copilot-chat-input');
        const form = document.getElementById('copilot-chat-form');
        if (input && form) {
            input.value = cleanPrompt;
            form.requestSubmit();
            return;
        }
        attempts += 1;
        if (attempts < 40) {
            setTimeout(trySubmit, 75);
        }
    };
    trySubmit();
};

window.handleInlineAiExtractSubmit = function (event, form) {
    const textEl = form.querySelector('textarea[name="text_content"]');
    const fileEl = form.querySelector('input[type="file"][name="audio_file"]');
    const hasText = Boolean(textEl && textEl.value && textEl.value.trim().length > 0);
    const hasFile = Boolean(fileEl && fileEl.files && fileEl.files.length > 0);

    if (!hasText && !hasFile) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        document.dispatchEvent(new CustomEvent('showToast', {
            detail: { message: 'يرجى كتابة نص المحادثة أو إرفاق ملف صوتي للتحليل أولاً.', type: 'warning' }
        }));
        if (textEl) textEl.focus();
        return false;
    }

    const modalBody = document.getElementById('ai-modal-body');
    if (modalBody) {
        modalBody.innerHTML = '<div class="p-10 flex flex-col items-center justify-center gap-3 text-center"><span class="loading loading-spinner loading-md text-accent"></span><span class="text-xs font-semibold text-base-content/70">جاري تحليل البيانات واستخراج الكيانات بالذكاء الاصطناعي...</span></div>';
    }
    const modal = document.getElementById('ai_extract_modal');
    if (modal && typeof modal.showModal === 'function' && !modal.open) {
        modal.showModal();
    }
    return true;
};

window.closeCopilot = function () {
    const flyout = document.getElementById('copilot-flyout');
    if (flyout) {
        flyout.classList.remove('flex');
        flyout.classList.add('hidden');
        sessionStorage.setItem('nexus_copilot_open', 'false');
    }
};

document.addEventListener('keydown', function (evt) {
    if (evt.key === 'Escape' && !document.querySelector('dialog[open]')) {
        const flyout = document.getElementById('copilot-flyout');
        if (flyout && !flyout.classList.contains('hidden')) {
            window.closeCopilot();
        }
    }
});

// استعادة حالة درج المساعد الذكي عبر التنقل السلس المعزز بـ HTMX Boost أو التحميل الكامل
function restoreCopilotState() {
    const flyout = document.getElementById('copilot-flyout');
    if (!flyout) return;
    if (sessionStorage.getItem('nexus_copilot_open') === 'true') {
        if (document.getElementById('copilot-messages')) {
            flyout.classList.remove('hidden');
            flyout.classList.add('flex');
        } else if (window.innerWidth >= 1024) {
            window.openCopilot();
        } else {
            window.closeCopilot();
        }
    }
}
document.addEventListener('DOMContentLoaded', restoreCopilotState);
document.addEventListener('htmx:afterSettle', restoreCopilotState);

// إغلاق مودال الاستخراج الذكي بالذكاء الاصطناعي بشكل مركزي على مستوى كامل النظام
document.addEventListener("closeAiModal", function () {
    const modal = document.getElementById("ai_extract_modal");
    if (modal && typeof modal.close === 'function') modal.close();
    if (typeof refreshCurrentView === 'function') {
        refreshCurrentView();
    } else {
        const refreshBtn = document.getElementById("btn-refresh-pipeline");
        if (refreshBtn) refreshBtn.click();
    }
});

// =========================================================================
// البحث السريع (Omnibar) — نصي أولاً، فوري، مع تنقل بلوحة المفاتيح
// Baymard:recent-sears + keyboard-navigation + clear-button-padding
// =========================================================================
const QUICK_SEARCH_RECENTS_KEY = 'nexus_quick_search_recents';
let _quickSearchTimer = null;
let _quickSearchItems = [];
let _quickSearchIndex = -1;

function qsGetRecents() {
    try { return JSON.parse(localStorage.getItem(QUICK_SEARCH_RECENTS_KEY) || '[]').slice(0, 6); }
    catch (e) { return []; }
}
function qsSaveRecent(q) {
    if (!q || q.length < 2) return;
    const list = [q, ...qsGetRecents().filter(x => x !== q)].slice(0, 6);
    try { localStorage.setItem(QUICK_SEARCH_RECENTS_KEY, JSON.stringify(list)); } catch (e) { }
}
function qsRenderRecents() {
    const box = document.getElementById('quick-search-results');
    if (!box) return;
    const recents = qsGetRecents();
    _quickSearchItems = [];
    _quickSearchIndex = -1;
    if (!recents.length) {
        box.innerHTML = '<div class="p-8 text-center text-xs text-base-content/50">ابدأ بالكتابة لعرض نتائج العملاء والصفقات والتذاكر فوراً...</div>';
        return;
    }
    box.innerHTML = '<div class="px-3 pt-2 pb-1 text-[10px] font-mono uppercase tracking-wider text-base-content/50">عمليات البحث الأخيرة</div>' +
        recents.map((r, i) => `
            <button type="button" data-idx="${i}" data-recent="${escapeHtml(r)}"
                    class="qs-result flex items-center gap-3 w-full text-start px-3 py-2 rounded-xl hover:bg-base-200 transition-all">
                <svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5 text-base-content/50 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
                </svg>
                <span class="flex-1 min-w-0 truncate text-xs font-medium">${escapeHtml(r)}</span>
            </button>`).join('');
    box.querySelectorAll('.qs-result').forEach(el => {
        el.addEventListener('click', () => {
            const input = document.getElementById('quick-search-input');
            if (input) { input.value = el.dataset.recent || ''; input.dispatchEvent(new Event('input', { bubbles: true })); }
        });
    });
}
function qsHighlight() {
    const box = document.getElementById('quick-search-results');
    if (!box) return;
    box.querySelectorAll('.qs-result').forEach((el, i) => {
        el.classList.toggle('bg-primary/10', i === _quickSearchIndex);
        el.classList.toggle('text-primary', i === _quickSearchIndex);
    });
    const active = box.querySelectorAll('.qs-result')[_quickSearchIndex];
    if (active && typeof active.scrollIntoView === 'function') active.scrollIntoView({ block: 'nearest' });
}

window.openQuickSearch = function () {
    const dialog = document.getElementById('quick-search-dialog');
    const input = document.getElementById('quick-search-input');
    if (!dialog || !input) { window.location.href = '/search'; return; }
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    input.value = '';
    input.focus();
    qsRenderRecents();
};

document.addEventListener('input', function (e) {
    if (e.target && e.target.id === 'quick-search-input') {
        const q = e.target.value.trim();
        clearTimeout(_quickSearchTimer);
        if (q.length < 2) { qsRenderRecents(); return; }
        _quickSearchTimer = setTimeout(async () => {
            const box = document.getElementById('quick-search-results');
            if (!box) return;
            const callId = ++_qsCallCounter;
            try {
                // البحث النصي السريع عبر API البحث الهجين (بدون متجه عند غياب النموذج)
                const resp = await fetch(`/search/api?q=${encodeURIComponent(q)}&text_only=1&limit=8`, { headers: { 'Accept': 'application/json' } });
                if (!resp.ok) throw new Error('search failed');
                const data = await resp.json();
                if (callId !== _qsCallCounter) return; // تجاهل استجابة قديمة
                const items = (data.items || []).slice(0, 8);
                _quickSearchItems = items;
                _quickSearchIndex = -1;
                if (!items.length) {
                    box.innerHTML = '<div class="p-6 text-center text-xs text-base-content/50">لا توجد نتائج مطابقة.</div>';
                    return;
                }
                box.innerHTML = items.map((it, i) => {
                    const safeUrl = sanitizeSafeUrl(it.url);
                    const hasUrl = safeUrl !== '#';
                    return `
                    <a href="${escapeHtml(safeUrl)}" data-idx="${i}"
                       class="qs-result flex items-center gap-3 px-3 py-2 rounded-xl hover:bg-base-200 transition-all ${hasUrl ? '' : 'pointer-events-none opacity-60'}"
                       data-query="${escapeHtml(q)}">
                        <span class="w-2 h-2 rounded-full bg-primary shrink-0"></span>
                        <span class="flex-1 min-w-0 truncate text-xs font-medium">${escapeHtml(it.title || '')}</span>
                        <span class="text-[10px] text-base-content/50 font-mono shrink-0">${escapeHtml(it.type_label || '')}</span>
                    </a>`;
                }).join('');
                box.querySelectorAll('.qs-result').forEach(el => {
                    el.addEventListener('click', () => qsSaveRecent(el.dataset.query || q));
                });
            } catch (err) {
                // Fallback آمن: لا يعطل البحث، يعرض رابط البحث الكامل
                _quickSearchItems = [];
                box.innerHTML = '<div class="p-4 text-center text-xs text-base-content/60">تعذر البحث السريع. <a href="/search" class="link link-primary">استخدم البحث الذكي ←</a></div>';
            }
        }, 300);
    }
});
let _qsCallCounter = 0;

document.addEventListener('keydown', function (e) {
    const input = document.getElementById('quick-search-input');
    const dialog = document.getElementById('quick-search-dialog');
    const isOpen = dialog && (dialog.open || (typeof dialog.showModal === 'function' && dialog.matches(':modal')));
    if (!isOpen || !input || document.activeElement !== input) return;
    const results = document.querySelectorAll('#quick-search-results .qs-result');
    if (e.key === 'ArrowDown') {
        e.preventDefault();
        if (results.length) { _quickSearchIndex = (_quickSearchIndex + 1) % results.length; qsHighlight(); }
    } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        if (results.length) { _quickSearchIndex = (_quickSearchIndex - 1 + results.length) % results.length; qsHighlight(); }
    } else if (e.key === 'Enter') {
        e.preventDefault();
        const active = results[_quickSearchIndex];
        if (active) { qsSaveRecent(input.value.trim()); active.click(); }
        else if (input.value.trim().length >= 2) { qsSaveRecent(input.value.trim()); window.location.href = '/search?q=' + encodeURIComponent(input.value.trim()); }
    }
});

// =========================================================================
// دعم اختصارات لوحة المفاتيح للمستخدم المحترف (Keyboard Shortcuts)
// =========================================================================
document.addEventListener('keydown', function (e) {
    // 1. اختصار البحث السريع (Ctrl+K أو Cmd+K) — يفتح المودال النصي لا صفحة الفكتور
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (typeof window.openQuickSearch === 'function') window.openQuickSearch();
        else window.location.href = '/search';
    }

    // 2. دعم إغلاق النوافذ المفتوحة بمفتاح ESC (إغلاق Copilot يُعالج أعلاه فقط عند عدم وجود حوار مفتوح)
    if (e.key === 'Escape') {
        document.querySelectorAll('dialog[open]').forEach(d => {
            if (typeof d.close === 'function') d.close();
        });
    }
});
