/**
 * NexusCRM Analytics & Reporting JavaScript Module.
 * Strict compliance with AGENTS.md Rule 8: Zero inline scripts in Jinja templates.
 * Handles Frappe Charts rendering for revenue trends and HTMX drill-down interactions.
 */

let currentChart = null;

function renderRevenueChart() {
    const chartEl = document.getElementById("revenue-trend-chart");
    if (!chartEl) return;

    if (typeof frappe === "undefined" || !frappe.Chart) {
        return;
    }

    try {
        const dataEl = document.getElementById("analytics-trend-data");
        const rawJson = chartEl.dataset.trendChart || (dataEl ? dataEl.textContent : null);
        if (!rawJson) return;

        const chartData = JSON.parse(rawJson);
        if (!chartData || !chartData.labels || chartData.labels.length === 0) {
            if (currentChart && typeof currentChart.destroy === "function") {
                try { currentChart.destroy(); } catch (e) {}
            }
            currentChart = null;
            chartEl.innerHTML = '<div class="py-12 text-center text-xs text-base-content/40">لا توجد بيانات كافية للفترة المحددة.</div>';
            return;
        }

        // تنظيف المخطط السابق وأي tooltips متطايرة لمنع أخطاء removeChild
        if (currentChart && typeof currentChart.destroy === "function") {
            try { currentChart.destroy(); } catch (e) {}
        }
        currentChart = null;
        document.querySelectorAll(".graph-svg-tip").forEach((tip) => {
            if (tip && tip.parentNode) {
                tip.parentNode.removeChild(tip);
            }
        });

        chartEl.innerHTML = "";
        currentChart = new frappe.Chart("#revenue-trend-chart", {
            data: chartData,
            type: "line",
            height: 220,
            colors: ["#3b82f6", "#10b981"],
            lineOptions: {
                regionFill: 1,
                spline: 0,
                hideDots: 0,
            },
            axisOptions: {
                xIsSeries: true,
                shortenYAxisNumbers: 1,
            },
            tooltipOptions: {
                formatTooltipY: (d) => Number(d).toLocaleString() + " ر.س",
            },
        });
    } catch (err) {
        console.warn("Analytics chart render error:", err);
    }
}

function closeDrilldown() {
    const container = document.getElementById("analytics-drilldown-container");
    if (container) {
        container.innerHTML = "";
    }
}

// تشغيل التهيئة عند تحميل الصفحة
document.addEventListener("DOMContentLoaded", () => {
    renderRevenueChart();
});

// تنظيف المخطط السابق قبل الاستبدال لمنع تسريب الذاكرة (Memory Leak Prevention)
document.body.addEventListener("htmx:beforeSwap", (event) => {
    if (
        event.detail.target &&
        (event.detail.target.id === "analytics-container" ||
         (event.detail.target.querySelector && event.detail.target.querySelector("#revenue-trend-chart")))
    ) {
        if (currentChart && typeof currentChart.destroy === "function") {
            try { currentChart.destroy(); } catch (e) {}
            currentChart = null;
        }
    }
});

// إعادة الرسم بسلاسة بعد أي استبدال جزئي عبر HTMX (مثل تغيير الفلتر الزمني)
document.body.addEventListener("htmx:afterSwap", (event) => {
    if (
        event.detail.target &&
        (event.detail.target.id === "analytics-container" ||
         (event.detail.target.querySelector && event.detail.target.querySelector("#revenue-trend-chart")))
    ) {
        renderRevenueChart();
    }
});

// مراقبة تغيير الثيم (Light / Dark) لإعادة رسم المخطط بألوان متناسقة
const themeObserver = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
        if (mutation.type === "attributes" && mutation.attributeName === "data-theme") {
            setTimeout(renderRevenueChart, 150);
            break;
        }
    }
});
themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

// إعادة التوافق مع تغيير أبعاد الشاشة
let resizeTimeout;
window.addEventListener("resize", () => {
    clearTimeout(resizeTimeout);
    resizeTimeout = setTimeout(renderRevenueChart, 250);
});
