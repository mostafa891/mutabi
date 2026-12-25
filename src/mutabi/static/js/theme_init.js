/**
 * Mutabi Early Theme Initializer
 * يعيّن السمة المحددة قبل تصيير محتوى الصفحة لمنع الوميض البصري (FOUC).
 */
(function () {
    var saved = localStorage.getItem("nexus-theme") || "mutabi-light";
    document.documentElement.setAttribute("data-theme", saved);
})();
