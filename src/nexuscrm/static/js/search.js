/**
 * وظائف صفحة البحث الدلالي المعزولة (NexusCRM Semantic Search)
 * تتوافق مع القاعدة 8 في AGENTS.md (عزل أكواد JS في ملفات خارجية).
 * تشمل:
 * 1. استمرارية النتائج في sessionStorage للعودة لها فورياً.
 * 2. سجل آخر 6 عمليات بحث في localStorage مع شريط الأزرار السريعة (Recent Searches Chips).
 * 3. زر مسح البحث الفوري.
 */

const RECENT_SEARCHES_KEY = 'nexus_recent_searches';
const LAST_SEARCH_QUERY_KEY = 'nexus_last_search_query';
const LAST_SEARCH_HTML_KEY = 'nexus_last_search_html';

function setSearchTargetType(targetType) {
    const input = document.getElementById('search-target-type-input');
    if (input) {
        input.value = targetType;
    }

    document.querySelectorAll('.search-tab-btn').forEach(btn => {
        if (btn.getAttribute('data-type') === targetType) {
            btn.className = 'search-tab-btn px-3.5 py-1.5 rounded-xl font-bold transition-all bg-primary text-primary-content shadow-xs';
        } else {
            btn.className = 'search-tab-btn px-3.5 py-1.5 rounded-xl font-bold transition-all text-base-content/75 hover:text-base-content hover:bg-base-300/60';
        }
    });

    const searchInput = document.getElementById('global-semantic-search-input');
    if (searchInput && searchInput.value.trim().length > 0) {
        if (window.htmx) {
            htmx.trigger(searchInput, 'search');
        }
    }
}

function getRecentSearches() {
    try {
        const raw = localStorage.getItem(RECENT_SEARCHES_KEY);
        return raw ? JSON.parse(raw) : [];
    } catch (_) {
        return [];
    }
}

function saveRecentSearch(query) {
    if (!query || !query.trim()) return;
    const cleanQ = query.trim();
    let searches = getRecentSearches();
    searches = searches.filter(s => s.toLowerCase() !== cleanQ.toLowerCase());
    searches.unshift(cleanQ);
    if (searches.length > 6) searches = searches.slice(0, 6);
    try {
        localStorage.setItem(RECENT_SEARCHES_KEY, JSON.stringify(searches));
    } catch (_) {}
    renderRecentSearchesChips();
}

function renderRecentSearchesChips() {
    const container = document.getElementById('recent-searches-chips');
    if (!container) return;
    const searches = getRecentSearches();
    container.replaceChildren();
    if (searches.length === 0) {
        container.classList.add('hidden');
        return;
    }

    container.classList.remove('hidden');

    const label = document.createElement('span');
    label.className = 'text-[11px] text-base-content/50 font-semibold me-1';
    label.textContent = 'آخر عمليات البحث:';
    container.appendChild(label);

    searches.forEach((s) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'badge badge-sm badge-ghost hover:badge-primary text-[11px] py-1 px-2.5 rounded-lg cursor-pointer transition-all';
        btn.textContent = s;
        btn.addEventListener('click', () => applyRecentSearch(s));
        container.appendChild(btn);
    });

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'text-[10px] text-base-content/40 hover:text-error ms-2 cursor-pointer transition-colors';
    clearBtn.title = 'مسح السجل';
    clearBtn.textContent = '× مسح السجل';
    clearBtn.addEventListener('click', clearRecentSearchesHistory);
    container.appendChild(clearBtn);
}

function applyRecentSearch(query) {
    const input = document.getElementById('global-semantic-search-input');
    if (!input) return;
    input.value = query;
    toggleClearButton(true);
    if (window.htmx) {
        htmx.trigger(input, 'search');
    }
}

function clearRecentSearchesHistory() {
    try {
        localStorage.removeItem(RECENT_SEARCHES_KEY);
    } catch (_) {}
    renderRecentSearchesChips();
}

function clearSearch() {
    const input = document.getElementById('global-semantic-search-input');
    if (input) {
        input.value = '';
        input.focus();
    }
    toggleClearButton(false);
    try {
        sessionStorage.removeItem(LAST_SEARCH_QUERY_KEY);
        sessionStorage.removeItem(LAST_SEARCH_HTML_KEY);
    } catch (_) {}

    const resultsContainer = document.getElementById('search-results-container');
    if (resultsContainer) {
        if (window.htmx) {
            htmx.ajax('GET', '/search', { target: '#search-results-container', swap: 'innerHTML' });
        }
    }
    renderRecentSearchesChips();
}

function toggleClearButton(show) {
    const btn = document.getElementById('btn-clear-search');
    if (btn) {
        if (show) {
            btn.classList.remove('hidden');
        } else {
            btn.classList.add('hidden');
        }
    }
}

document.addEventListener('DOMContentLoaded', () => {
    const input = document.getElementById('global-semantic-search-input');
    const resultsContainer = document.getElementById('search-results-container');

    renderRecentSearchesChips();

    if (input) {
        // استعادة آخر جلسة بحث إن وجدت في sessionStorage
        const lastQuery = sessionStorage.getItem(LAST_SEARCH_QUERY_KEY);
        const lastHtml = sessionStorage.getItem(LAST_SEARCH_HTML_KEY);
        if (!input.value && lastQuery && lastHtml && resultsContainer) {
            input.value = lastQuery;
            resultsContainer.innerHTML = lastHtml;
            toggleClearButton(true);
        } else if (input.value) {
            toggleClearButton(true);
        }

        input.addEventListener('input', () => {
            toggleClearButton(input.value.trim().length > 0);
        });

        input.addEventListener('focus', () => {
            renderRecentSearchesChips();
        });

        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                if (window.htmx) {
                    htmx.trigger(input, 'search');
                }
            }
        });
    }
});

// حفظ نتيجة البحث في sessionStorage وسجل البحث في localStorage فور وصول النتائج
document.addEventListener('htmx:afterSwap', (evt) => {
    if (evt.detail.target && evt.detail.target.id === 'search-results-container') {
        const input = document.getElementById('global-semantic-search-input');
        if (input && input.value.trim()) {
            const query = input.value.trim();
            saveRecentSearch(query);
            try {
                sessionStorage.setItem(LAST_SEARCH_QUERY_KEY, query);
                sessionStorage.setItem(LAST_SEARCH_HTML_KEY, evt.detail.target.innerHTML);
            } catch (_) {}
            toggleClearButton(true);
        }
    }
});
