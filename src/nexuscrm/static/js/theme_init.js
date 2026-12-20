/**
 * NexusCRM Early Theme Initializer
 * يعيّن السمة المحددة قبل تصيير محتوى الصفحة لمنع الوميض البصري (FOUC).
 */
(function () {
    var saved = localStorage.getItem("nexus-theme") || "nexus-light";
    document.documentElement.setAttribute("data-theme", saved);
})();
