/**
 * NexusCRM Visual Workflow Canvas Builder (Drawflow Controller)
 * يدير لوحة الرسم التفاعلية، السحب والإفلات، وربط العقد بالأسلاك، وحفظ المخطط الشبكي.
 */

function escWfHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

class NexusWorkflowBuilder {
    constructor(containerId, workflowId, initialGraph = null) {
        this.container = document.getElementById(containerId);
        this.workflowId = workflowId;
        this.initialGraph = initialGraph || { nodes: [] };
        const dataEl = document.getElementById("workflow-builder-data");
        this.triggerType = (dataEl && dataEl.getAttribute("data-trigger-type")) || "contact.created";
        this.editor = null;
        this.selectedNodeId = null;

        this.init();
    }

    init() {
        if (!this.container || typeof Drawflow === "undefined") {
            console.error("Drawflow library or container not found.");
            return;
        }

        // 1. تهيئة محرك Drawflow
        this.editor = new Drawflow(this.container);
        this.editor.reroute = false;
        this.editor.curvature = 0.5;
        this.editor.force_first_input = true; // تمكين الإفلات المغناطيسي على كامل جسم العقدة
        this.editor.start();

        // ضمان سلاسة السحب في كامل مساحة المتصفح ومنع تجمد العقد عند مرور الفأرة فوق الألواح أو خروجها
        document.addEventListener("mousemove", (e) => {
            if (this.editor && (this.editor.drag || this.editor.editor_selected || this.editor.connection)) {
                this.editor.position(e);
            }
        });
        document.addEventListener("mouseup", (e) => {
            if (this.editor && (this.editor.drag || this.editor.editor_selected || this.editor.connection)) {
                this.editor.dragEnd(e);
            }
        });

        // 2. إعداد أحداث السحب والإفلات (Drag & Drop)
        this.setupDragAndDrop();

        // 3. إعداد أحداث النقر واختيار العقد لتعديل الخصائص
        this.setupSelectionEvents();

        // 4. إعداد معترضات التحقق من صحة التوصيل ومنع الحلقات (Connection & DAG Interceptors)
        this.setupConnectionInterceptors();

        // 5. أزرار التحكم باللوحة والتقريب والحفظ
        this.setupCanvasControls();

        // 6. استيراد المخطط الأولي إن وُجد (يدعم صيغة Drawflow الأصلية وصيغة NexusGraph المعيارية)
        if (this.initialGraph && this.initialGraph.drawflow && this.initialGraph.drawflow.Home && Object.keys(this.initialGraph.drawflow.Home.data || {}).length > 0) {
            const dataObj = this.initialGraph.drawflow.Home.data;
            for (const key in dataObj) {
                const node = dataObj[key];
                if (node.typenode === undefined) node.typenode = false;
                if (node.data && node.data.type === "trigger" && !node.data.action) {
                    node.data.action = this.triggerType;
                }
                if (!node.html) {
                    const nodeType = (node.data && node.data.type) || node.name || "action";
                    node.html = this.buildNodeHtml(nodeType, node.name, node.data || {});
                }
            }
            this.editor.import(this.initialGraph);
        } else if (this.initialGraph && this.initialGraph.nodes && this.initialGraph.nodes.length > 0) {
            this.importGraph(this.initialGraph);
        } else {
            // إضافة عقدة مشغل افتراضية في البداية
            this.addNodeAtPosition("trigger", 150, 180, {
                title: "بداية المسار",
                type: "trigger",
                action: this.triggerType
            });
        }
    }

    updateZoomDisplay() {
        const zoomResetBtn = document.getElementById("btn-zoom-reset");
        if (zoomResetBtn && this.editor) {
            const pct = Math.round((this.editor.zoom || 1) * 100);
            zoomResetBtn.textContent = `${pct}%`;
        }
    }

    setupCanvasControls() {
        // أزرار التقريب
        const zoomInBtn = document.getElementById("btn-zoom-in");
        if (zoomInBtn) {
            zoomInBtn.addEventListener("click", () => {
                this.editor.zoom_in();
                this.updateZoomDisplay();
            });
        }

        const zoomOutBtn = document.getElementById("btn-zoom-out");
        if (zoomOutBtn) {
            zoomOutBtn.addEventListener("click", () => {
                this.editor.zoom_out();
                this.updateZoomDisplay();
            });
        }

        const zoomResetBtn = document.getElementById("btn-zoom-reset");
        if (zoomResetBtn) {
            zoomResetBtn.addEventListener("click", () => {
                this.editor.zoom_reset();
                this.updateZoomDisplay();
            });
        }

        // الاستماع لحدث التكبير/التصغير في Drawflow عند استخدام عجلة الفأرة
        if (this.editor && typeof this.editor.on === "function") {
            this.editor.on("zoom", () => this.updateZoomDisplay());
        }

        // زر مسح اللوحة (DaisyUI Modal)
        const clearBtn = document.getElementById("btn-clear-canvas");
        const clearModal = document.getElementById("clear_canvas_modal");
        const confirmClearBtn = document.getElementById("btn-confirm-clear-canvas");

        if (clearBtn && clearModal && confirmClearBtn) {
            clearBtn.addEventListener("click", () => clearModal.showModal());
            confirmClearBtn.addEventListener("click", () => {
                this.editor.clear();
                this.linearGraph = { nodes: [], connections: [] };
                this.selectedNodeId = null;
                const inspector = document.getElementById("node-inspector-drawer");
                if (inspector) inspector.classList.add("hidden");
                if (this.currentMode === "linear") {
                    this.renderLinearSteps();
                }
                clearModal.close();
                this.showToast("تم مسح اللوحة بنجاح", "info");
            });
        }

        // زر حفظ المخطط
        const saveBtn = document.getElementById("btn-save-canvas");
        if (saveBtn) {
            saveBtn.addEventListener("click", () => this.saveToServer());
        }

        // زر إغلاق لوحة الخصائص
        const closeInspectorBtn = document.getElementById("btn-close-inspector");
        if (closeInspectorBtn) {
            closeInspectorBtn.addEventListener("click", () => {
                const inspector = document.getElementById("node-inspector-drawer");
                if (inspector) inspector.classList.add("hidden");
            });
        }
    }

    setupDragAndDrop() {
        // التقاط العناصر القابلة للسحب من القائمة الجانبية
        const draggableItems = document.querySelectorAll(".workflow-draggable-node");
        let isDragging = false;

        draggableItems.forEach(item => {
            // أ. سحب العقدة للكانفاس (Drag & Drop)
            item.addEventListener("dragstart", (e) => {
                isDragging = true;
                const nodeType = item.getAttribute("data-node-type");
                const nodeAction = item.getAttribute("data-node-action") || "";
                const nodeTitle = item.getAttribute("data-node-title") || "عقدة جديدة";

                if (nodeType === "trigger" && this.hasExistingTriggerNode()) {
                    this.showToast("يحتوي المسار بالفعل على عقدة مشغل بداية واحدة", "warning");
                    return;
                }
                e.dataTransfer.setData("nodeType", nodeType);
                e.dataTransfer.setData("nodeAction", nodeAction);
                e.dataTransfer.setData("nodeTitle", nodeTitle);
            });

            item.addEventListener("dragend", () => {
                setTimeout(() => { isDragging = false; }, 100);
            });

            // ب. النقر المباشر للإدراج والربط التلقائي فوراً (One-Click Quick Add & Auto-Wire)
            item.addEventListener("click", () => {
                if (isDragging) return;

                const nodeType = item.getAttribute("data-node-type");
                const nodeAction = item.getAttribute("data-node-action") || "";
                const nodeTitle = item.getAttribute("data-node-title") || "عقدة جديدة";

                if (nodeType === "trigger" && this.hasExistingTriggerNode()) {
                    this.showToast("يحتوي المسار بالفعل على عقدة مشغل بداية واحدة", "warning");
                    return;
                }

                // حساب موقع ذكي للعقدة الجديدة بناءً على العقدة السابقة
                const src = this.getAvailableSourceNode();
                let posX = 150;
                let posY = 180;

                if (src && src.node) {
                    posX = (src.node.pos_x || 150) + 280;
                    posY = src.node.pos_y || 180;
                    if (src.port === "output_2") {
                        posY += 90; // إزاحة رأسية لفرع False
                    }
                } else {
                    const raw = this.editor.export();
                    const allNodes = Object.values((raw && raw.drawflow && raw.drawflow.Home && raw.drawflow.Home.data) || {});
                    if (allNodes.length > 0) {
                        const maxX = Math.max(...allNodes.map(n => n.pos_x || 0));
                        posX = maxX + 280;
                    }
                }

                const newNodeId = this.addNodeAtPosition(nodeType, posX, posY, {
                    title: nodeTitle,
                    action: nodeAction
                });

                if (newNodeId) {
                    this.autoConnectNewNode(newNodeId);
                    this.selectedNodeId = newNodeId;
                }
            });
        });

        // السماح بالإفلات على مساحة اللوحة
        this.container.addEventListener("dragover", (e) => e.preventDefault());
        this.container.addEventListener("drop", (e) => {
            e.preventDefault();
            const nodeType = e.dataTransfer.getData("nodeType");
            const nodeAction = e.dataTransfer.getData("nodeAction");
            const nodeTitle = e.dataTransfer.getData("nodeTitle");

            if (!nodeType) return;
            if (nodeType === "trigger" && this.hasExistingTriggerNode()) {
                this.showToast("يحتوي المسار بالفعل على عقدة مشغل بداية واحدة", "warning");
                return;
            }

            // حساب الإحداثيات بالنسبة للكانفاس بدقة متناهية تحت مؤشر الفأرة
            const precanvasRect = this.editor.precanvas.getBoundingClientRect();
            const precanvasX = precanvasRect.x !== undefined ? precanvasRect.x : precanvasRect.left;
            const precanvasY = precanvasRect.y !== undefined ? precanvasRect.y : precanvasRect.top;
            const zoom = this.editor.zoom || 1;
            const posX = (e.clientX - precanvasX) / zoom;
            const posY = (e.clientY - precanvasY) / zoom;

            const newNodeId = this.addNodeAtPosition(nodeType, posX, posY, {
                title: nodeTitle,
                action: nodeAction
            });

            // ربط السلك تلقائياً بالعقدة السابقة أو المحددة
            if (newNodeId) {
                this.autoConnectNewNode(newNodeId);
                this.selectedNodeId = newNodeId;
            }
        });
    }

    /**
     * استكشاف المنفذ الحر المتاح في عقدة ما (Output 1 أو Output 2)
     */
    getFreeOutputPort(node) {
        if (!node || !node.outputs) return null;
        const out1 = node.outputs.output_1;
        const out2 = node.outputs.output_2;

        if (out1 && (!out1.connections || out1.connections.length === 0)) {
            return "output_1";
        }
        if (out2 && (!out2.connections || out2.connections.length === 0)) {
            return "output_2";
        }
        return null;
    }

    /**
     * تحديد العقدة المصدر المؤهلة للربط بالعقدة الجديدة:
     * 1. العقدة المحددة حالياً إن كان لديها مخرج شاغر.
     * 2. آخر عقدة في المسار أفقياً تمتلك مخرجاً شاغراً.
     */
    getAvailableSourceNode(excludeNodeId = null) {
        const raw = this.editor.export();
        const dataNodes = (raw && raw.drawflow && raw.drawflow.Home && raw.drawflow.Home.data) ? raw.drawflow.Home.data : {};

        // 1. أولوية أولى: العقدة المحددة حالياً
        if (this.selectedNodeId && String(this.selectedNodeId) !== String(excludeNodeId)) {
            const selNode = dataNodes[this.selectedNodeId];
            if (selNode) {
                const port = this.getFreeOutputPort(selNode);
                if (port) {
                    return { id: this.selectedNodeId, port: port, node: selNode };
                }
            }
        }

        // 2. أولوية ثانية: أقصى عقدة يميناً تمتلك مخرجاً حراً
        const candidates = Object.values(dataNodes).filter(n => {
            if (excludeNodeId && String(n.id) === String(excludeNodeId)) return false;
            return this.getFreeOutputPort(n) !== null;
        });

        if (candidates.length === 0) return null;

        candidates.sort((a, b) => (b.pos_x || 0) - (a.pos_x || 0));
        const best = candidates[0];
        return { id: best.id, port: this.getFreeOutputPort(best), node: best };
    }

    /**
     * التوصيل التلقائي الذكي للعقدة المنشأة حديثاً ورسم أسلاك الـ SVG فوراً
     */
    autoConnectNewNode(newNodeId) {
        if (!newNodeId) return;
        const newNode = this.editor.getNodeFromId(newNodeId);
        if (!newNode || !newNode.inputs || Object.keys(newNode.inputs).length === 0) {
            // عقدة المشغل trigger لا تقبل أي مدخلات
            return;
        }

        const src = this.getAvailableSourceNode(newNodeId);
        if (!src || String(src.id) === String(newNodeId)) return;

        try {
            this.editor.addConnection(src.id, newNodeId, src.port, "input_1");
            const updateWires = () => {
                try {
                    this.editor.updateConnectionNodes(`node-${src.id}`);
                    this.editor.updateConnectionNodes(`node-${newNodeId}`);
                } catch (e) {
                    // ignore
                }
            };
            updateWires();
            setTimeout(updateWires, 40);
            setTimeout(updateWires, 150);

            const portDesc = src.port === "output_2" ? "فرع False" : (src.node && src.node.data && src.node.data.type === "condition" ? "فرع True" : "");
            const msg = portDesc ? `تم ربط العقدة تلقائياً بـ (${portDesc})` : "تم توصيل العقدة الجديدة بالسلسلة تلقائياً";
            this.showToast(msg, "success");
        } catch (e) {
            console.warn("Auto-connect warning:", e);
        }
    }

    addNodeAtPosition(type, posX, posY, meta = {}) {
        let name = meta.title || "عقدة";
        let className = `node-${type}`;
        let inputs = 1;
        let outputs = 1;
        let nodeData = {
            type: type,
            action: meta.action || "",
            config: {}
        };

        if (type === "trigger") {
            inputs = 0;
            outputs = 1;
        } else if (type === "condition") {
            inputs = 1;
            outputs = 2; // Output 1: True, Output 2: False
            nodeData.config = { field: "cart.total", operator: ">=", value: 500 };
        } else if (type === "delay") {
            inputs = 1;
            outputs = 1;
            nodeData.config = { minutes: 60 };
        } else if (type === "action") {
            inputs = 1;
            outputs = 1;
            if (meta.action === "update_contact_stage") {
                nodeData.config = { action: "update_contact_stage", stage: "qualified" };
            } else if (meta.action === "send_whatsapp") {
                nodeData.config = { action: "send_whatsapp", phone: "{{contact.phone}}", message: "مرحباً بك! نسعد بتواصلك معنا." };
            } else if (meta.action === "create_ticket") {
                nodeData.config = { action: "create_ticket", priority: "medium", subject: "متابعة تلقائية للعميل", description: "تم إنشاء التذكرة تلقائياً عبر مسار العمل." };
            } else if (meta.action === "send_email") {
                nodeData.config = { action: "send_email", to_email: "{{contact.email}}", subject: "مرحباً بك في أنظمتنا", body: "عزيزنا العميل {{contact.name}}، يسعدنا انضمامك إلينا!" };
            } else if (meta.action === "create_deal") {
                nodeData.config = { action: "create_deal", title: "صفقة جديدة: {{contact.name}}", value: 1000, currency: "SAR", stage: "lead", probability: 50, notes: "تم فتح الصفقة آلياً عبر مسار العمل" };
            } else if (meta.action === "create_interaction") {
                nodeData.config = { action: "create_interaction", summary: "متابعة آلية للعميل", details: "تم تسجيل هذا التفاعل تلقائياً بواسطة مسار العمل." };
            } else if (meta.action === "webhook") {
                nodeData.config = { action: "webhook", url: "https://api.example.com/webhook", method: "POST" };
            }
        }

        if (meta.config && typeof meta.config === "object") {
            nodeData.config = Object.assign({}, nodeData.config, meta.config);
        }

        const html = this.buildNodeHtml(type, name, nodeData);
        return this.editor.addNode(name, inputs, outputs, posX, posY, className, nodeData, html);
    }

    buildNodeHtml(type, title, data) {
        let iconSvg = "";
        let badgeColor = "";
        let bodyDesc = "";
        const cfg = (data && data.config) || {};

        if (type === "trigger") {
            badgeColor = "text-[#8c6a21]";
            iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M13 10V3L4 14h7v7l9-11h-7z"/></svg>`;
            bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="opacity-65">حدث:</span> <bdi dir="ltr" class="font-mono font-bold text-primary">${escWfHtml(data.action || this.triggerType || "contact.created")}</bdi></div>`;
        } else if (type === "condition") {
            badgeColor = "text-indigo-600";
            iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4"/></svg>`;
            bodyDesc = `<div class="truncate text-[11px] font-mono leading-tight" dir="ltr"><span class="font-semibold">${escWfHtml(cfg.field || 'deal.value')}</span> ${escWfHtml(cfg.operator || '==')} <span class="font-bold text-primary">${escWfHtml(cfg.value !== undefined ? cfg.value : '10000')}</span></div><div class="mt-1 flex justify-between text-[10px] leading-none"><span class="text-emerald-600 font-bold">✓ صحيح (True)</span><span class="text-rose-600 font-bold">✕ خاطئ (False)</span></div>`;
        } else if (type === "delay") {
            badgeColor = "text-amber-600";
            iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>`;
            bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="opacity-65">تأخير:</span> <bdi dir="ltr" class="font-mono font-bold text-amber-600">${escWfHtml(cfg.minutes || 60)}</bdi> <span class="font-semibold text-amber-600">دقيقة</span></div>`;
        } else {
            badgeColor = "text-emerald-600";
            const act = data.action || "";
            if (act === "send_email") {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M3 8l7.89 5.26a2 2 0 002.22 0L21 8M5 19h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="opacity-65">إلى:</span> <bdi dir="ltr" class="font-mono text-emerald-700">${escWfHtml(cfg.to_email || cfg.recipient || cfg.to || '{{contact.email}}')}</bdi></div>`;
            } else if (act === "create_deal") {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M12 8c-1.657 0-3 .895-3 2s1.343 2 3 2 3 .895 3 2-1.343 2-3 2m0-8c1.11 0 2.08.402 2.599 1M12 8V7m0 1v8m0 0v1m0-1c-1.11 0-2.08-.402-2.599-1M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight"><bdi dir="ltr" class="font-mono font-bold text-emerald-700">${escWfHtml(cfg.value || 0)} SAR</bdi> &bull; <span class="opacity-70">${escWfHtml(cfg.title || 'صفقة جديدة')}</span></div>`;
            } else if (act === "create_ticket") {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M15 5v2m0 4v2m0 4v2M5 5a2 2 0 00-2 2v3a2 2 0 110 4v3a2 2 0 002 2h14a2 2 0 002-2v-3a2 2 0 110-4V7a2 2 0 00-2-2H5z"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="font-medium">${escWfHtml(cfg.subject || 'متابعة')}</span> &bull; <span class="badge badge-xs badge-ghost font-mono uppercase text-[9px]">${escWfHtml(cfg.priority || 'medium')}</span></div>`;
            } else if (act === "update_contact_stage") {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="opacity-65">مرحلة:</span> <span class="badge badge-xs badge-success badge-outline font-bold font-mono text-[9px]">${escWfHtml(cfg.stage || 'qualified')}</span></div>`;
            } else if (act === "send_whatsapp") {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="opacity-65">واتساب:</span> <bdi dir="ltr" class="font-mono font-bold text-emerald-700">${escWfHtml(cfg.phone || '{{contact.phone}}')}</bdi></div>`;
            } else if (act === "create_interaction") {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="opacity-65">نشاط:</span> <span class="font-semibold text-emerald-700">${escWfHtml(cfg.summary || 'متابعة')}</span></div>`;
            } else if (act === "webhook") {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M10 20l4-16m4 4l4 4-4 4M6 16l-4-4 4-4"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight" dir="ltr"><span class="badge badge-xs badge-info font-mono text-[9px]">${escWfHtml(cfg.method || 'POST')}</span> <span class="opacity-65 font-mono">${escWfHtml(cfg.url || '')}</span></div>`;
            } else {
                iconSvg = `<svg class="w-3.5 h-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M5 13l4 4L19 7"/></svg>`;
                bodyDesc = `<div class="truncate text-[11px] leading-tight"><span class="font-bold text-emerald-700">${escWfHtml(act || "تنفيذ عملية")}</span></div>`;
            }
        }

        return `
            <div class="drawflow-node-content h-full flex flex-col justify-between" dir="rtl">
                <div class="drawflow-node-header flex items-center justify-between">
                    <div class="flex items-center gap-1.5 font-bold ${badgeColor} truncate">
                        ${iconSvg}
                        <span class="truncate max-w-[170px] text-xs">${escWfHtml(title)}</span>
                    </div>
                </div>
                <div class="drawflow-node-body text-[11px] text-base-content/70">
                    ${bodyDesc}
                </div>
            </div>
        `;
    }

    setupSelectionEvents() {
        this.editor.on("nodeSelected", (id) => {
            this.selectedNodeId = id;
            this.openNodeInspector(id);
        });

        this.editor.on("nodeUnselected", () => {
            this.selectedNodeId = null;
            const inspector = document.getElementById("node-inspector-drawer");
            if (inspector) inspector.classList.add("hidden");
        });

        // إشعار فوري عند تحديد مسار ربط (سلك بين عقدتين)
        this.editor.on("connectionSelected", (info) => {
            this.showToast("تم تحديد مسار الربط — اضغط Delete أو Backspace أو زر الفأرة الأيمن لحذفه", "info");
        });

        // ضمان تحديد المسار عند النقر المباشر عليه (Click Fallback)
        this.container.addEventListener("click", (e) => {
            if (e.target && e.target.classList && e.target.classList.contains("main-path")) {
                if (!this.editor.connection_selected) {
                    e.target.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, view: window }));
                }
            }
        });

        // تمكين مفتاحي Backspace و Delete في كامل مساحة اللوحة لفك المسار المحدد أو العقدة
        document.addEventListener("keydown", (e) => {
            const activeTag = document.activeElement ? document.activeElement.tagName : "";
            if (activeTag === "INPUT" || activeTag === "TEXTAREA" || activeTag === "SELECT" || (document.activeElement && document.activeElement.isContentEditable)) {
                return;
            }
            if ((e.key === "Delete" || e.key === "Backspace") && this.editor && this.editor.connection_selected) {
                e.preventDefault();
                this.editor.removeConnection();
                this.showToast("تم فك مسار الربط وحذفه بنجاح", "success");
            }
        });

        // تمكين النقر المزدوج (Double Click) على سلك التوصيل لفكه فوراً
        if (this.editor.precanvas) {
            this.editor.precanvas.addEventListener("dblclick", (e) => {
                if (e.target.classList.contains("main-path") && this.editor.connection_selected) {
                    this.editor.removeConnection();
                    this.showToast("تم فك مسار الربط وحذفه بالنقر المزدوج", "success");
                }
            });
        }
    }

    /**
     * التحقق من وجود مسار موجه بين عقدتين على الكانفاس لكشف الحلقات اللانهائية
     */
    hasPath(fromId, toId) {
        if (String(fromId) === String(toId)) return true;
        const visited = new Set();
        const queue = [String(fromId)];

        while (queue.length > 0) {
            const curr = queue.shift();
            if (curr === String(toId)) return true;
            if (visited.has(curr)) continue;
            visited.add(curr);

            const node = this.editor.getNodeFromId(curr);
            if (!node || !node.outputs) continue;

            for (const outKey in node.outputs) {
                const conns = node.outputs[outKey].connections || [];
                for (const c of conns) {
                    const nextId = String(c.node);
                    if (!visited.has(nextId)) {
                        queue.push(nextId);
                    }
                }
            }
        }
        return false;
    }

    /**
     * معترضات التوصيل الذكي: منع التوصيل الذاتي، كشف الحلقات، وتفرد فروع الشرط
     */
    setupConnectionInterceptors() {
        if (!this.editor || typeof this.editor.on !== "function") return;

        this.editor.on("connectionCreated", (info) => {
            const sourceId = String(info.output_id);
            const targetId = String(info.input_id);
            const outClass = info.output_class;
            const inClass = info.input_class;

            // 1. منع التوصيل الذاتي للعقدة مع نفسها
            if (sourceId === targetId) {
                this.editor.removeSingleConnection(info.output_id, info.input_id, outClass, inClass);
                this.showToast("لا يمكن توصيل العقدة بنفسها (Self-Loop غير مسموح)!", "error");
                return;
            }

            // 2. منع التوصيل بعقدة المشغل (عقدة البداية لا تتلقى أي وصلات)
            const targetNode = this.editor.getNodeFromId(info.input_id);
            if (targetNode && targetNode.data && targetNode.data.type === "trigger") {
                this.editor.removeSingleConnection(info.output_id, info.input_id, outClass, inClass);
                this.showToast("عقدة البداية المشغلة (Trigger) لا يمكن أن تتلقى أي اتصالات واردة!", "error");
                return;
            }

            // 3. منع ربط طرفي الشرط (صحيح وخاطئ) بنفس العقدة المستهدفة
            const sourceNode = this.editor.getNodeFromId(info.output_id);
            if (sourceNode && sourceNode.data && sourceNode.data.type === "condition") {
                const otherOutClass = outClass === "output_1" ? "output_2" : "output_1";
                const otherConns = (sourceNode.outputs && sourceNode.outputs[otherOutClass] && sourceNode.outputs[otherOutClass].connections) || [];
                const isSameTarget = otherConns.some(c => String(c.node) === targetId);

                if (isSameTarget) {
                    this.editor.removeSingleConnection(info.output_id, info.input_id, outClass, inClass);
                    this.showToast("لا يمكن ربط فرع الإيجاب (صحيح) وفرع السلب (خاطئ) بنفس العقدة المستهدفة!", "error");
                    return;
                }
            }

            // 4. منع الحلقات التكرارية اللانهائية (DAG Cycle Detection)
            // إذا كان هناك مسار قائم بالفعل من الهدف إلى المصدر، فالتوصيل سينشئ حلقة مغلقة
            // نتحقق بعد استبعاد الاتصال المنشأ للتو
            if (this.hasPathExcludingCurrent(targetId, sourceId, info)) {
                this.editor.removeSingleConnection(info.output_id, info.input_id, outClass, inClass);
                this.showToast("هذا الرابط يسبب حلقة تكرارية لانهائية ممنوعة (Cycle Detected)!", "error");
                return;
            }

            // 5. ضمان سلك واحد فقط لكل منفذ مخرج ليتطابق العرض البصري مع تصدير المخطط (1-to-1)
            const outConns = (sourceNode && sourceNode.outputs && sourceNode.outputs[outClass] && sourceNode.outputs[outClass].connections) || [];
            if (outConns.length > 1) {
                const oldConns = outConns.filter(c => !(String(c.node) === targetId && c.output === inClass));
                oldConns.forEach(old => {
                    try {
                        this.editor.removeSingleConnection(info.output_id, old.node, outClass, old.output);
                    } catch (err) {
                        // ignore
                    }
                });
                this.showToast("تم تحديث مسار المخرج بالسلك الجديد", "info");
            }
        });
    }

    hasExistingTriggerNode() {
        if (!this.editor) return false;
        const raw = this.editor.export();
        const dataNodes = (raw && raw.drawflow && raw.drawflow.Home && raw.drawflow.Home.data) || {};
        return Object.values(dataNodes).some(n => n && n.data && n.data.type === "trigger");
    }

    /**
     * فحص مسار بالكانفاس مع استثناء الرابط الجديد تجنباً للنتائج الزائفة
     */
    hasPathExcludingCurrent(fromId, toId, currentConn) {
        if (String(fromId) === String(toId)) return true;
        const visited = new Set();
        const queue = [String(fromId)];

        while (queue.length > 0) {
            const curr = queue.shift();
            if (curr === String(toId)) return true;
            if (visited.has(curr)) continue;
            visited.add(curr);

            const node = this.editor.getNodeFromId(curr);
            if (!node || !node.outputs) continue;

            for (const outKey in node.outputs) {
                const conns = node.outputs[outKey].connections || [];
                for (const c of conns) {
                    // استبعاد الرابط الحالي إن تطابق
                    if (curr === String(currentConn.output_id) && String(c.node) === String(currentConn.input_id)) {
                        continue;
                    }
                    const nextId = String(c.node);
                    if (!visited.has(nextId)) {
                        queue.push(nextId);
                    }
                }
            }
        }
        return false;
    }

    insertVariableAtCursor(targetId, variableTag) {
        const el = document.getElementById(targetId);
        if (!el) return;
        const start = el.selectionStart !== undefined ? el.selectionStart : el.value.length;
        const end = el.selectionEnd !== undefined ? el.selectionEnd : el.value.length;
        const text = el.value;
        el.value = text.substring(0, start) + variableTag + text.substring(end);
        const newPos = start + variableTag.length;
        el.selectionStart = newPos;
        el.selectionEnd = newPos;
        el.focus();
        el.dispatchEvent(new Event("input", { bubbles: true }));
    }

    renderVariablePills(targetInputId) {
        const pills = [
            { label: "اسم العميل", tag: "{{contact.name}}" },
            { label: "بريد العميل", tag: "{{contact.email}}" },
            { label: "هاتف العميل", tag: "{{contact.phone}}" },
            { label: "مرحلة العميل", tag: "{{contact.stage}}" },
            { label: "قيمة الصفقة", tag: "{{deal.value}}" },
            { label: "عنوان الصفقة", tag: "{{deal.title}}" },
            { label: "رقم التذكرة", tag: "{{ticket.id}}" },
            { label: "اسم الموظف", tag: "{{agent.name}}" },
        ];
        const pillsHtml = pills.map(p => `
            <button type="button"
                    class="btn btn-xs btn-ghost border border-base-300 bg-base-100 hover:bg-primary/10 hover:border-primary hover:text-primary transition-all rounded-full px-2 py-0 text-[10px] font-medium inline-flex items-center gap-1 shadow-2xs"
                    onclick="window.workflowBuilder.insertVariableAtCursor('${targetInputId}', '${p.tag}')">
                <svg class="w-2.5 h-2.5 shrink-0 opacity-60" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"/></svg>
                <span>${p.label}</span>
            </button>
        `).join("");

        return `
            <div class="mt-1.5 p-2 rounded-xl bg-base-200/50 border border-base-content/5 space-y-1.5">
                <div class="flex items-center justify-between text-[10px] text-base-content/60 font-semibold">
                    <span class="flex items-center gap-1">
                        <svg class="w-3 h-3 text-primary" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 7h.01M7 3h5c.512 0 1.024.195 1.414.586l7 7a2 2 0 010 2.828l-7 7a2 2 0 01-2.828 0l-7-7A1.994 1.994 0 013 12V7a4 4 0 014-4z"/></svg>
                        <span>إدراج المتغيرات الحية (Pill Picker)</span>
                    </span>
                    <span class="text-[9px] opacity-60 font-mono">Caret Insert</span>
                </div>
                <div class="flex flex-wrap gap-1">
                    ${pillsHtml}
                </div>
            </div>
        `;
    }

    renderActionFields(actionType, config = {}) {
        if (actionType === "send_email") {
            return `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">البريد المستلم (Recipient)</span></label>
                        <input type="text" id="cfg-email-to" class="input input-sm input-bordered w-full rounded-xl font-mono text-xs" value="${escWfHtml(config.to_email || config.recipient || config.to || '{{contact.email}}')}" placeholder="{{contact.email}}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان الرسالة (Subject)</span></label>
                        <input type="text" id="cfg-email-subject" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(config.subject || 'إشعار من NexusCRM')}" placeholder="عنوان الرسالة">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">محتوى البريد (Body)</span></label>
                        <textarea id="cfg-email-body" rows="3" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs" placeholder="مرحباً {{contact.name}}...">${escWfHtml(config.body || config.message || '')}</textarea>
                        ${this.renderVariablePills('cfg-email-body')}
                    </div>
                </div>
            `;
        } else if (actionType === "create_deal") {
            const stages = [
                { val: "lead", lbl: "عميل محتمل (Lead)" },
                { val: "qualified", lbl: "مؤهل (Qualified)" },
                { val: "proposal", lbl: "تقديم عرض (Proposal)" },
                { val: "negotiation", lbl: "تفاوض (Negotiation)" },
                { val: "won", lbl: "صفقة ناجحة (Won)" },
                { val: "lost", lbl: "صفقة خاسرة (Lost)" }
            ];
            const currentStage = (config.stage || "lead").toLowerCase();
            const stageOptions = stages.map(s => `<option value="${s.val}" ${currentStage === s.val ? 'selected' : ''}>${s.lbl}</option>`).join("");

            return `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان الصفقة (Title)</span></label>
                        <input type="text" id="cfg-deal-title" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(config.title || 'صفقة: {{contact.name}}')}">
                        ${this.renderVariablePills('cfg-deal-title')}
                    </div>
                    <div class="grid grid-cols-2 gap-2">
                        <div>
                            <label class="label py-0"><span class="label-text font-bold text-xs">القيمة المتوقعة</span></label>
                            <input type="number" id="cfg-deal-value" class="input input-sm input-bordered w-full rounded-xl font-mono text-xs" value="${escWfHtml(config.value !== undefined ? config.value : 1000)}" min="0" step="100">
                        </div>
                        <div>
                            <label class="label py-0"><span class="label-text font-bold text-xs">احتمالية الإغلاق (%)</span></label>
                            <input type="number" id="cfg-deal-prob" class="input input-sm input-bordered w-full rounded-xl font-mono text-xs" value="${escWfHtml(config.probability !== undefined ? config.probability : 50)}" min="0" max="100">
                        </div>
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">مرحلة الكانبان المستهدفة</span></label>
                        <select id="cfg-deal-stage" class="select select-sm select-bordered w-full rounded-xl text-xs">
                            ${stageOptions}
                        </select>
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">ملاحظات الصفقة</span></label>
                        <input type="text" id="cfg-deal-notes" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(config.notes || 'تم فتح الصفقة آلياً عبر مسار العمل')}">
                        ${this.renderVariablePills('cfg-deal-notes')}
                    </div>
                </div>
            `;
        } else if (actionType === "create_ticket") {
            const priorities = ["low", "medium", "high", "urgent"];
            const currentPriority = (config.priority || "medium").toLowerCase();
            const prioOptions = priorities.map(p => `<option value="${p}" ${currentPriority === p ? 'selected' : ''}>${p.toUpperCase()}</option>`).join("");

            return `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">موضوع التذكرة</span></label>
                        <input type="text" id="cfg-ticket-subject" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(config.subject || 'متابعة تلقائية')}">
                        ${this.renderVariablePills('cfg-ticket-subject')}
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">الأولوية وحساب SLA</span></label>
                        <select id="cfg-ticket-priority" class="select select-sm select-bordered w-full rounded-xl text-xs font-mono">
                            ${prioOptions}
                        </select>
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">تفاصيل التذكرة</span></label>
                        <textarea id="cfg-ticket-desc" rows="2" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs">${escWfHtml(config.description || 'تم إنشاء التذكرة تلقائياً عبر مسار العمل.')}</textarea>
                        ${this.renderVariablePills('cfg-ticket-desc')}
                    </div>
                    <p class="text-[10px] text-base-content/50">سيتم إسناد التذكرة تلقائياً للموظف الأقل حملاً (Least-Loaded Agent) وفق سياسة SLA.</p>
                </div>
            `;
        } else if (actionType === "update_contact_stage") {
            const stages = [
                { val: "lead", lbl: "عميل محتمل (Lead)" },
                { val: "qualified", lbl: "مؤهل (Qualified)" },
                { val: "proposal", lbl: "تقديم عرض (Proposal)" },
                { val: "negotiation", lbl: "تفاوض (Negotiation)" },
                { val: "won", lbl: "صفقة ناجحة (Won)" },
                { val: "lost", lbl: "صفقة خاسرة (Lost)" }
            ];
            const currentStage = (config.stage || "qualified").toLowerCase();
            const stageOptions = stages.map(s => `<option value="${s.val}" ${currentStage === s.val ? 'selected' : ''}>${s.lbl}</option>`).join("");

            return `
                <div class="space-y-3">
                    <label class="label py-0"><span class="label-text font-bold text-xs">المرحلة الجديدة للعميل</span></label>
                    <select id="cfg-stage-select" class="select select-sm select-bordered w-full rounded-xl text-xs">
                        ${stageOptions}
                    </select>
                </div>
            `;
        } else if (actionType === "send_whatsapp") {
            return `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">رقم الهاتف المستهدف</span></label>
                        <input type="text" id="cfg-wa-phone" class="input input-sm input-bordered w-full rounded-xl font-mono text-xs" value="${escWfHtml(config.phone || '{{contact.phone}}')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">نص الرسالة</span></label>
                        <textarea id="cfg-wa-msg" rows="3" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs">${escWfHtml(config.message || config.body || (config.template ? ('قالب: ' + config.template) : ''))}</textarea>
                        ${this.renderVariablePills('cfg-wa-msg')}
                    </div>
                </div>
            `;
        } else if (actionType === "create_interaction") {
            return `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان النشاط / التفاعل</span></label>
                        <input type="text" id="cfg-interact-summary" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(config.summary || 'متابعة آلية')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">تفاصيل النشاط</span></label>
                        <textarea id="cfg-interact-details" rows="3" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs">${escWfHtml(config.details || config.raw_text || '')}</textarea>
                        ${this.renderVariablePills('cfg-interact-details')}
                    </div>
                </div>
            `;
        } else if (actionType === "webhook") {
            const methods = ["POST", "GET", "PUT", "PATCH"];
            const currentMethod = (config.method || "POST").toUpperCase();
            const methodOptions = methods.map(m => `<option value="${m}" ${currentMethod === m ? 'selected' : ''}>${m}</option>`).join("");

            return `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">رابط الـ Webhook الخارجي</span></label>
                        <input type="url" id="cfg-webhook-url" class="input input-sm input-bordered w-full rounded-xl font-mono text-xs" value="${escWfHtml(config.url || 'https://api.example.com/webhook')}" placeholder="https://api.example.com/webhook">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">طريقة الـ HTTP (Method)</span></label>
                        <select id="cfg-webhook-method" class="select select-sm select-bordered w-full rounded-xl text-xs font-mono">
                            ${methodOptions}
                        </select>
                    </div>
                    <p class="text-[10px] text-base-content/50">يتم توقيع حمولة الطلب أوتوماتيكياً بواسطة ترويسة <code class="font-mono font-bold text-primary">X-Nexus-Signature-256</code> عبر مفتاح HMAC السري.</p>
                </div>
            `;
        }
        return `<p class="text-xs text-base-content/50">إجراء غير معرف</p>`;
    }

    openNodeInspector(nodeId) {
        const node = this.editor.getNodeFromId(nodeId);
        if (!node) return;

        const inspector = document.getElementById("node-inspector-drawer");
        const titleEl = document.getElementById("inspector-node-title");
        const bodyEl = document.getElementById("inspector-node-body");

        if (!inspector || !titleEl || !bodyEl) return;

        titleEl.textContent = `${node.name} (عقدة #${nodeId})`;

        const data = node.data || {};
        const config = data.config || {};
        let formHtml = "";

        const safeNodeId = escWfHtml(nodeId);
        if (data.type === "delay") {
            formHtml = `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان العقدة</span></label>
                        <input type="text" id="cfg-node-title" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(node.name || 'انتظار مؤقت')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">مدة الانتظار (بالدقائق)</span></label>
                        <input type="number" id="cfg-delay-minutes" class="input input-sm input-bordered w-full rounded-xl font-mono text-xs" value="${escWfHtml(config.minutes || 60)}" min="1">
                    </div>
                    <div class="flex gap-1.5 flex-wrap">
                        <button type="button" class="btn btn-xs btn-outline rounded-lg" onclick="document.getElementById('cfg-delay-minutes').value=5">5 دقائق</button>
                        <button type="button" class="btn btn-xs btn-outline rounded-lg" onclick="document.getElementById('cfg-delay-minutes').value=60">ساعة</button>
                        <button type="button" class="btn btn-xs btn-outline rounded-lg" onclick="document.getElementById('cfg-delay-minutes').value=1440">يوم</button>
                        <button type="button" class="btn btn-xs btn-outline rounded-lg" onclick="document.getElementById('cfg-delay-minutes').value=2880">يومان</button>
                    </div>
                    <p class="text-[11px] text-base-content/50">سيتم إيقاف تشغيل المسار وإيقاظه تلقائياً في الخلفية بعد هذه المدة دون حجز أي موارد.</p>
                </div>
            `;
        } else if (data.type === "condition") {
            formHtml = `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان العقدة</span></label>
                        <input type="text" id="cfg-node-title" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(node.name || 'شرط فحص')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">حقل الفحص (Field Path)</span></label>
                        <input type="text" id="cfg-cond-field" class="input input-sm input-bordered w-full rounded-xl font-mono text-xs" value="${escWfHtml(config.field || 'deal.value')}">
                        <div class="flex gap-1 flex-wrap mt-1">
                            <button type="button" class="btn btn-xs btn-outline rounded-lg font-mono text-[10px]" onclick="document.getElementById('cfg-cond-field').value='deal.value'">deal.value</button>
                            <button type="button" class="btn btn-xs btn-outline rounded-lg font-mono text-[10px]" onclick="document.getElementById('cfg-cond-field').value='contact.stage'">contact.stage</button>
                            <button type="button" class="btn btn-xs btn-outline rounded-lg font-mono text-[10px]" onclick="document.getElementById('cfg-cond-field').value='contact.email'">contact.email</button>
                            <button type="button" class="btn btn-xs btn-outline rounded-lg font-mono text-[10px]" onclick="document.getElementById('cfg-cond-field').value='ticket.priority'">ticket.priority</button>
                            <button type="button" class="btn btn-xs btn-outline rounded-lg font-mono text-[10px] text-primary" onclick="document.getElementById('cfg-cond-field').value='last_webhook.status'" title="حالة استجابة الويب هوك الأخير">last_webhook.status</button>
                        </div>
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">نوع المقارنة (Operator)</span></label>
                        <select id="cfg-cond-op" class="select select-sm select-bordered w-full rounded-xl text-xs font-mono font-medium">
                            <option value="==" ${config.operator === '==' ? 'selected' : ''}>== يساوي (Equal)</option>
                            <option value="!=" ${config.operator === '!=' ? 'selected' : ''}>!= لا يساوي (Not Equal)</option>
                            <option value=">" ${config.operator === '>' ? 'selected' : ''}>&gt; أكبر من (Greater)</option>
                            <option value="<" ${config.operator === '<' ? 'selected' : ''}>&lt; أصغر من (Less)</option>
                            <option value=">=" ${config.operator === '>=' ? 'selected' : ''}>&gt;= أكبر من أو يساوي (GTE)</option>
                            <option value="<=" ${config.operator === '<=' ? 'selected' : ''}>&lt;= أصغر من أو يساوي (LTE)</option>
                            <option value="contains" ${config.operator === 'contains' ? 'selected' : ''}>contains يحتوي على</option>
                            <option value="not_contains" ${config.operator === 'not_contains' ? 'selected' : ''}>not_contains لا يحتوي على</option>
                            <option value="is_empty" ${config.operator === 'is_empty' ? 'selected' : ''}>is_empty فارغ أو غير محدد</option>
                            <option value="in_list" ${config.operator === 'in_list' ? 'selected' : ''}>in_list ضمن قائمة (مفصولة بفواصل)</option>
                        </select>
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">القيمة المستهدفة (Value)</span></label>
                        <input type="text" id="cfg-cond-val" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(config.value !== undefined ? config.value : '10000')}">
                    </div>
                    <div class="p-2.5 rounded-xl bg-base-200/50 text-[10px] space-y-1.5 border border-base-content/5">
                        <div class="flex items-center gap-1.5 text-emerald-600 font-bold">
                            <span class="w-2.5 h-2.5 rounded-full bg-emerald-500 inline-block shadow-xs"></span>
                            <span>المخرج 1 (الأخضر العلوي): يتحقق الشرط (True)</span>
                        </div>
                        <div class="flex items-center gap-1.5 text-rose-600 font-bold">
                            <span class="w-2.5 h-2.5 rounded-full bg-rose-500 inline-block shadow-xs"></span>
                            <span>المخرج 2 (الأحمر السفلي): لا يتحقق الشرط (False)</span>
                        </div>
                    </div>
                    <div class="pt-2 border-t border-base-content/10 space-y-2">
                        <label class="label py-0"><span class="label-text font-bold text-xs">التفريع التلقائي السريع</span></label>
                        <div class="grid grid-cols-2 gap-2">
                            <button type="button"
                                    id="btn-branch-true"
                                    class="btn btn-xs btn-outline btn-success rounded-xl font-bold gap-1 shadow-2xs hover:text-white"
                                    onmousedown="event.stopPropagation()"
                                    onclick="event.stopPropagation(); window.workflowBuilder.branchCondition('${safeNodeId}', 'true')">
                                <svg class="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"/></svg>
                                <span>+ تفريع True</span>
                            </button>
                            <button type="button"
                                    id="btn-branch-false"
                                    class="btn btn-xs btn-outline btn-error rounded-xl font-bold gap-1 shadow-2xs hover:text-white"
                                    onmousedown="event.stopPropagation()"
                                    onclick="event.stopPropagation(); window.workflowBuilder.branchCondition('${safeNodeId}', 'false')">
                                <svg class="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"/></svg>
                                <span>+ تفريع False</span>
                            </button>
                        </div>
                    </div>
                </div>
            `;
        } else if (data.type === "action") {
            const actTypes = [
                { val: "send_email", lbl: "إرسال بريد إلكتروني (Email)" },
                { val: "create_deal", lbl: "إنشاء صفقة بيعية (Pipeline Deal)" },
                { val: "create_ticket", lbl: "إنشاء تذكرة دعم (Support Ticket)" },
                { val: "update_contact_stage", lbl: "تحديث مرحلة العميل (Update Stage)" },
                { val: "send_whatsapp", lbl: "إرسال رسالة واتساب (WhatsApp)" },
                { val: "create_interaction", lbl: "تسجيل نشاط / تفاعل (Interaction)" },
                { val: "webhook", lbl: "استدعاء Webhook خارجي" }
            ];
            const currentAct = data.action || "send_email";
            const actOptions = actTypes.map(a => `<option value="${a.val}" ${currentAct === a.val ? 'selected' : ''}>${a.lbl}</option>`).join("");

            formHtml = `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان العقدة</span></label>
                        <input type="text" id="cfg-node-title" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(node.name || 'إجراء')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">نوع الإجراء التلقائي</span></label>
                        <select id="cfg-act-type" class="select select-sm select-bordered w-full rounded-xl text-xs font-bold">
                            ${actOptions}
                        </select>
                    </div>
                    <div id="cfg-action-fields-container" class="pt-2 border-t border-base-content/10">
                        ${this.renderActionFields(currentAct, config)}
                    </div>
                </div>
            `;
        } else {
            const triggerTypes = [
                { val: "contact.created", lbl: "إنشاء عميل جديد (Contact Created)" },
                { val: "deal.stage_changed", lbl: "تغيير مرحلة صفقة (Deal Stage Changed)" },
                { val: "ticket.created", lbl: "إنشاء تذكرة دعم فني (Ticket Created)" },
                { val: "ticket.sla_breached", lbl: "خرق اتفاقية مستوى الخدمة (SLA Breached)" },
                { val: "webhook.received", lbl: "استقبال إشارة Webhook خارجية (Webhook)" },
                { val: "scheduled.cron", lbl: "تشغيل مجدول زمني دوري (Cron Schedule)" },
                { val: "contact.stage_changed", lbl: "تغيير مرحلة تصنيف العميل (Stage Changed)" },
                { val: "manual", lbl: "تشغيل يدوي فوري (Manual Execution)" }
            ];
            const currentTrig = data.action || "contact.created";
            const trigOptions = triggerTypes.map(t => `<option value="${t.val}" ${currentTrig === t.val ? 'selected' : ''}>${t.lbl}</option>`).join("");

            formHtml = `
                <div class="space-y-3">
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان العقدة</span></label>
                        <input type="text" id="cfg-node-title" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(node.name || 'مشغل المسار')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">نوع المشغل (Trigger Event)</span></label>
                        <select id="cfg-trigger-action" class="select select-sm select-bordered w-full rounded-xl text-xs font-mono font-medium">
                            ${trigOptions}
                        </select>
                    </div>
                    <div class="bg-base-200/50 p-2.5 rounded-2xl text-[11px] text-base-content/60 space-y-1">
                        <span class="font-bold block text-primary">المشغل المعتمد:</span>
                        <p>يبدأ هذا المسار أوتوماتيكياً في الخلفية بمجرد وقوع هذا الحدث داخل النظام أو استلام إشارته من الخارج.</p>
                    </div>
                </div>
            `;
        }

        bodyEl.innerHTML = `
            <div class="space-y-4">
                ${formHtml}
                <div class="pt-3 border-t border-base-content/10 flex justify-between">
                    <button type="button" class="btn btn-error btn-xs btn-outline rounded-xl font-bold" onclick="window.workflowBuilder.deleteSelectedNode()">حذف العقدة</button>
                    <button type="button" class="btn btn-primary btn-xs rounded-xl font-bold shadow-sm" onclick="window.workflowBuilder.saveNodeConfig('${safeNodeId}')">تطبيق التغييرات</button>
                </div>
            </div>
        `;

        const actSelect = document.getElementById("cfg-act-type");
        if (actSelect) {
            actSelect.addEventListener("change", (e) => {
                const newAct = e.target.value;
                const container = document.getElementById("cfg-action-fields-container");
                if (container) {
                    container.innerHTML = this.renderActionFields(newAct, node.data.config || {});
                }
            });
        }

        inspector.classList.remove("hidden");
    }

    saveNodeConfig(nodeId) {
        const node = this.editor.getNodeFromId(nodeId);
        if (!node) return;

        const data = JSON.parse(JSON.stringify(node.data || {}));
        data.config = data.config && typeof data.config === "object" ? data.config : {};
        let newTitle = node.name || "عقدة";
        const titleEl = document.getElementById("cfg-node-title");
        if (titleEl && titleEl.value.trim()) {
            newTitle = titleEl.value.trim();
        }

        if (data.type === "delay") {
            const minEl = document.getElementById("cfg-delay-minutes");
            if (minEl) data.config.minutes = Math.max(1, parseInt(minEl.value, 10) || 60);
        } else if (data.type === "condition") {
            const fEl = document.getElementById("cfg-cond-field");
            const opEl = document.getElementById("cfg-cond-op");
            const vEl = document.getElementById("cfg-cond-val");
            if (fEl && opEl && vEl) {
                data.config = { field: fEl.value.trim(), operator: opEl.value, value: vEl.value.trim() };
            }
        } else if (data.type === "action") {
            const aEl = document.getElementById("cfg-act-type");
            const act = aEl ? aEl.value : data.action;
            if (data.action !== act) {
                data.config = {};
            }
            data.action = act;
            data.config.action = act;

            if (act === "send_email") {
                const toEl = document.getElementById("cfg-email-to");
                const subEl = document.getElementById("cfg-email-subject");
                const bodyEl = document.getElementById("cfg-email-body");
                if (toEl) {
                    data.config.to_email = toEl.value.trim();
                    delete data.config.recipient;
                }
                if (subEl) data.config.subject = subEl.value.trim();
                if (bodyEl) data.config.body = bodyEl.value.trim();
            } else if (act === "create_deal") {
                const titleInput = document.getElementById("cfg-deal-title");
                const valEl = document.getElementById("cfg-deal-value");
                const stageEl = document.getElementById("cfg-deal-stage");
                const probEl = document.getElementById("cfg-deal-prob");
                const notesEl = document.getElementById("cfg-deal-notes");
                if (titleInput) data.config.title = titleInput.value.trim();
                if (valEl) data.config.value = parseFloat(valEl.value) || 0;
                if (stageEl) data.config.stage = stageEl.value;
                if (probEl) data.config.probability = parseInt(probEl.value, 10) || 50;
                if (notesEl) data.config.notes = notesEl.value.trim();
            } else if (act === "create_ticket") {
                const subEl = document.getElementById("cfg-ticket-subject");
                const prioEl = document.getElementById("cfg-ticket-priority");
                const descEl = document.getElementById("cfg-ticket-desc");
                if (subEl) data.config.subject = subEl.value.trim();
                if (prioEl) data.config.priority = prioEl.value;
                if (descEl) data.config.description = descEl.value.trim();
            } else if (act === "update_contact_stage") {
                const stageEl = document.getElementById("cfg-stage-select");
                if (stageEl) data.config.stage = stageEl.value;
            } else if (act === "send_whatsapp") {
                const phEl = document.getElementById("cfg-wa-phone");
                const msgEl = document.getElementById("cfg-wa-msg");
                if (phEl) data.config.phone = phEl.value.trim();
                if (msgEl) data.config.message = msgEl.value.trim();
            } else if (act === "create_interaction") {
                const sumEl = document.getElementById("cfg-interact-summary");
                const detEl = document.getElementById("cfg-interact-details");
                if (sumEl) data.config.summary = sumEl.value.trim();
                if (detEl) data.config.details = detEl.value.trim();
            } else if (act === "webhook") {
                const urlEl = document.getElementById("cfg-webhook-url");
                const methEl = document.getElementById("cfg-webhook-method");
                if (urlEl) data.config.url = urlEl.value.trim();
                if (methEl) data.config.method = methEl.value;
            }
        } else if (data.type === "trigger") {
            const trigEl = document.getElementById("cfg-trigger-action");
            if (trigEl) {
                data.action = trigEl.value;
                data.config.action = trigEl.value;
                this.triggerType = trigEl.value;
            }
        }

        // كتابة التعديلات في مخزن Drawflow الحقيقي (لأن getNodeFromId ترجع نسخة عميقة منفصلة!)
        this.editor.updateNodeDataFromId(nodeId, data);
        const activeMod = this.editor.module || "Home";
        if (this.editor.drawflow && this.editor.drawflow.drawflow && this.editor.drawflow.drawflow[activeMod] && this.editor.drawflow.drawflow[activeMod].data && this.editor.drawflow.drawflow[activeMod].data[nodeId]) {
            this.editor.drawflow.drawflow[activeMod].data[nodeId].name = newTitle;
        }

        // تحديث محتوى الكرت المرئي وتخزينه أيضاً في سجل Drawflow
        const html = this.buildNodeHtml(data.type, newTitle, data);
        if (this.editor.drawflow && this.editor.drawflow.drawflow && this.editor.drawflow.drawflow[activeMod] && this.editor.drawflow.drawflow[activeMod].data && this.editor.drawflow.drawflow[activeMod].data[nodeId]) {
            this.editor.drawflow.drawflow[activeMod].data[nodeId].html = html;
        }
        const nodeEl = document.getElementById(`node-${nodeId}`);
        if (nodeEl) {
            const contentEl = nodeEl.querySelector(".drawflow-node-content");
            if (contentEl) contentEl.outerHTML = html;
        }

        // إغلاق درج الخصائص بسلاسة بعد نجاح التطبيق
        const inspector = document.getElementById("node-inspector-drawer");
        if (inspector) inspector.classList.add("hidden");

        this.showToast("تم تحديث إعدادات العقدة بنجاح!", "success");
    }

    deleteSelectedNode() {
        if (this.selectedNodeId) {
            this.editor.removeNodeId(`node-${this.selectedNodeId}`);
            const inspector = document.getElementById("node-inspector-drawer");
            if (inspector) inspector.classList.add("hidden");
            this.selectedNodeId = null;
            this.showToast("تم حذف العقدة من اللوحة", "info");
        }
    }

    /**
     * التفريع التلقائي السريع لعقدة الشرط (True أو False) وربط الأسلاك لحظياً
     */
    branchCondition(nodeId, branch) {
        const sourceNode = this.editor.getNodeFromId(nodeId);
        if (!sourceNode) return;

        const isTrue = branch === "true" || branch === true;
        const outClass = isTrue ? "output_1" : "output_2";
        const branchLabel = isTrue ? "صحيح (True)" : "خاطئ (False)";

        // إحداثيات مدروسة لإنشاء العقدة الجديدة بتدفق طبيعي لليمين
        const posX = (sourceNode.pos_x || 200) + 290;
        const posY = (sourceNode.pos_y || 200) + (isTrue ? -40 : 80);

        const newTitle = isTrue ? "إجراء (عند تحقق الشرط)" : "إجراء (عند فشل الشرط)";
        const actionType = isTrue ? "send_email" : "create_ticket";

        const newNodeId = this.addNodeAtPosition("action", posX, posY, {
            title: newTitle,
            action: actionType,
            config: actionType === "send_email"
                ? { to_email: "{{contact.email}}", subject: "متابعة تلقائية", body: "مرحباً {{contact.name}}" }
                : { subject: "تذكرة تصعيد تلقائية", priority: "high", description: "فشل شرط المسار وتم فتح تذكرة متابعة." }
        });

        // ربط مخرج الشرط (output_1 أو output_2) بمدخل العقدة الجديدة
        try {
            this.editor.addConnection(String(nodeId), String(newNodeId), outClass, "input_1");
            this.editor.updateConnectionNodes(`node-${nodeId}`);
            this.editor.updateConnectionNodes(`node-${newNodeId}`);
        } catch (e) {
            console.error("Failed to connect branch:", e);
        }

        this.showToast(`تم إنشاء وتوصيل فرع ${branchLabel} بالعقدة الجديدة #${newNodeId}`, "success");

        // تحديد العقدة الجديدة وفتح لوحة خصائصها مباشرة
        setTimeout(() => {
            this.selectedNodeId = newNodeId;
            const el = document.getElementById(`node-${newNodeId}`);
            if (el) {
                document.querySelectorAll(".drawflow-node.selected").forEach(n => n.classList.remove("selected"));
                el.classList.add("selected");
            }
            this.openNodeInspector(newNodeId);
        }, 120);
    }

    /**
     * ترجمة مخطط Drawflow إلى كائن JSON المعياري الذي يفهمه محرك بايثون
     */
    exportNexusGraph() {
        const raw = this.editor.export();
        const drawflowNodes = (raw && raw.drawflow && raw.drawflow.Home && raw.drawflow.Home.data) ? raw.drawflow.Home.data : {};
        const nexusNodes = [];
        const connections = [];

        for (const [id, node] of Object.entries(drawflowNodes)) {
            const type = node.data ? node.data.type : "action";
            const config = node.data ? (node.data.config || {}) : {};
            if (node.data && node.data.action) {
                config.action = node.data.action;
            }

            let nextNodeId = null;
            let onTrueId = null;
            let onFalseId = null;

            if (type === "condition") {
                if (node.outputs && node.outputs.output_1 && node.outputs.output_1.connections && node.outputs.output_1.connections.length > 0) {
                    onTrueId = `node_${node.outputs.output_1.connections[0].node}`;
                    connections.push({ from: `node_${id}`, to: onTrueId, output_index: 0, input_index: 0 });
                }
                if (node.outputs && node.outputs.output_2 && node.outputs.output_2.connections && node.outputs.output_2.connections.length > 0) {
                    onFalseId = `node_${node.outputs.output_2.connections[0].node}`;
                    connections.push({ from: `node_${id}`, to: onFalseId, output_index: 1, input_index: 0 });
                }
            } else {
                if (node.outputs && node.outputs.output_1 && node.outputs.output_1.connections && node.outputs.output_1.connections.length > 0) {
                    nextNodeId = `node_${node.outputs.output_1.connections[0].node}`;
                    connections.push({ from: `node_${id}`, to: nextNodeId, output_index: 0, input_index: 0 });
                }
            }

            nexusNodes.push({
                id: `node_${id}`,
                type: type,
                name: node.name,
                config: config,
                position: { x: node.pos_x, y: node.pos_y },
                next: nextNodeId,
                on_true: onTrueId,
                on_false: onFalseId
            });
        }

        return { nodes: nexusNodes, connections: connections };
    }

    /**
     * استيراد مخطط NexusCRM وإعادة رسمه على الكانفاس مع كافة الأسلاك والروابط
     */
    importGraph(nexusGraph) {
        if (!nexusGraph || !nexusGraph.nodes) return;
        this.editor.clear();

        const idMap = {};
        let startX = 150;
        let startY = 180;

        nexusGraph.nodes.forEach((n, idx) => {
            const posX = (n.position && n.position.x !== undefined) ? n.position.x : (startX + (idx * 260));
            const posY = (n.position && n.position.y !== undefined) ? n.position.y : (startY + ((idx % 2) * 50));

            const newId = this.addNodeAtPosition(n.type, posX, posY, {
                title: n.name || n.type,
                action: (n.config && n.config.action) ? n.config.action : (n.data && n.data.action_type ? n.data.action_type : ""),
                config: n.config || n.data || {}
            });
            idMap[n.id] = newId;
            if (n.id !== undefined && n.id !== null) {
                idMap[String(n.id)] = newId;
            }
        });

        const resolveNodeId = (key) => {
            if (key === undefined || key === null) return null;
            if (idMap[key] !== undefined) return idMap[key];
            if (idMap[String(key)] !== undefined) return idMap[String(key)];
            return key;
        };

        const addedConnections = new Set();
        const safeAddConnection = (fromId, toId, outName, inName) => {
            const resolvedFrom = resolveNodeId(fromId);
            const resolvedTo = resolveNodeId(toId);
            if (!resolvedFrom || !resolvedTo || resolvedFrom === resolvedTo) return;
            const connKey = `${resolvedFrom}:${outName}->${resolvedTo}:${inName}`;
            if (addedConnections.has(connKey)) return;
            try {
                this.editor.addConnection(resolvedFrom, resolvedTo, outName, inName);
                addedConnections.add(connKey);
            } catch (e) {
                console.warn("Connection warning:", e);
            }
        };

        // 1. استعادة الروابط من مصفوفة connections إن وُجدت
        if (nexusGraph.connections && Array.isArray(nexusGraph.connections) && nexusGraph.connections.length > 0) {
            nexusGraph.connections.forEach(conn => {
                const outName = conn.output_index === 1 ? "output_2" : "output_1";
                safeAddConnection(conn.from, conn.to, outName, "input_1");
            });
        }

        // 2. إذا كانت connections غير مكتملة أو غائبة، نشتق الروابط من خصائص العقد (next, on_true, on_false)
        nexusGraph.nodes.forEach(n => {
            if (n.next) {
                safeAddConnection(n.id, n.next, "output_1", "input_1");
            }
            if (n.on_true) {
                safeAddConnection(n.id, n.on_true, "output_1", "input_1");
            }
            if (n.on_false) {
                safeAddConnection(n.id, n.on_false, "output_2", "input_1");
            }
            if (n.data && n.data.next_node) {
                safeAddConnection(n.id, n.data.next_node, "output_1", "input_1");
            }
        });

        // 3. ملاذ إضافي: إذا كان المخطط يحتوي على أكثر من عقدة ولم يتم إنشاء أي وصلة إطلاقاً، ربط تسلسلي
        if (addedConnections.size === 0 && nexusGraph.nodes.length > 1) {
            for (let i = 0; i < nexusGraph.nodes.length - 1; i++) {
                const curr = nexusGraph.nodes[i];
                const next = nexusGraph.nodes[i + 1];
                safeAddConnection(curr.id, next.id, "output_1", "input_1");
            }
        }

        // 4. إجبار Drawflow على حساب ورسم منحنيات SVG للأسلاك فوراً وبعد اكتمال الـ DOM Layout
        const updateAllWires = () => {
            Object.values(idMap).forEach(nid => {
                try {
                    this.editor.updateConnectionNodes(`node-${nid}`);
                } catch (e) {
                    // ignore
                }
            });
        };

        updateAllWires();
        setTimeout(updateAllWires, 50);
        setTimeout(updateAllWires, 200);
    }

    async saveToServer() {
        const graph = (this.currentMode === "linear" && this.linearGraph) ? this.linearGraph : this.exportNexusGraph();
        const saveBtn = document.getElementById("btn-save-canvas");
        if (saveBtn) {
            saveBtn.disabled = true;
            saveBtn.classList.add("opacity-75");
        }

        try {
            const resp = await fetch(`/workflows/${this.workflowId}/graph`, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ workflow_graph: graph })
            });

            if (resp.ok) {
                this.showToast("تم حفظ مخطط المسار بنجاح في قاعدة البيانات!", "success");
            } else {
                const err = await resp.json().catch(() => ({}));
                let errMsg = "فشل حفظ المسار";
                if (err.detail) {
                    if (err.detail.errors && Array.isArray(err.detail.errors) && err.detail.errors.length > 0) {
                        errMsg = "فشل التحقق من المخطط: " + err.detail.errors.join(" • ");
                    } else if (err.detail.message) {
                        errMsg = err.detail.message;
                    } else if (typeof err.detail === "string") {
                        errMsg = err.detail;
                    }
                }
                this.showToast(errMsg, "error");
            }
        } catch (e) {
            // في حالة تشغيل الصفحة دون خادم API (Static Demo)، نعتبر الحفظ ناجحاً محلياً
            if (window.location.protocol === "file:" || window.location.hostname.includes("github.io")) {
                this.showToast("تم حفظ وتحديث مخطط المسار بنجاح (وضع المعاينة التفاعلية)!", "success");
            } else {
                this.showToast("خطأ في الاتصال بالخادم", "error");
            }
        } finally {
            if (saveBtn) {
                saveBtn.disabled = false;
                saveBtn.classList.remove("opacity-75");
            }
        }
    }

    /**
     * تبديل نمط الاستوديو بين لوحة الكانفاس الحرة (Canvas) والمحرر الخطي المبسط (Linear)
     */
    switchMode(mode) {
        this.currentMode = mode;
        const canvasContainer = document.getElementById("workflow-canvas-mode");
        const linearContainer = document.getElementById("workflow-linear-mode");
        const tabCanvas = document.getElementById("tab-mode-canvas");
        const tabLinear = document.getElementById("tab-mode-linear");
        const zoomControls = document.getElementById("canvas-zoom-controls");

        if (mode === "linear") {
            // تصدير الرسم من الكانفاس إلى صيغة المخطط المعياري
            this.linearGraph = this.exportNexusGraph();
            if (canvasContainer) canvasContainer.classList.add("hidden");
            if (linearContainer) linearContainer.classList.remove("hidden");
            if (zoomControls) zoomControls.classList.add("hidden");

            if (tabCanvas) {
                tabCanvas.classList.remove("btn-primary");
                tabCanvas.classList.add("btn-ghost", "text-base-content/70");
            }
            if (tabLinear) {
                tabLinear.classList.remove("btn-ghost", "text-base-content/70");
                tabLinear.classList.add("btn-primary");
            }

            this.renderLinearSteps();
        } else {
            // وضع الكانفاس: إظهار الحاوية أولاً لضمان حساب إحداثيات الأسلاك على أبعاد غير صفرية
            if (canvasContainer) canvasContainer.classList.remove("hidden");
            if (linearContainer) linearContainer.classList.add("hidden");
            if (zoomControls) zoomControls.classList.remove("hidden");
            if (this.linearGraph && this.linearGraph.nodes && this.linearGraph.nodes.length > 0) {
                this.importGraph(this.linearGraph);
            }

            if (tabLinear) {
                tabLinear.classList.remove("btn-primary");
                tabLinear.classList.add("btn-ghost", "text-base-content/70");
            }
            if (tabCanvas) {
                tabCanvas.classList.remove("btn-ghost", "text-base-content/70");
                tabCanvas.classList.add("btn-primary");
            }
        }
    }

    renderLinearSteps() {
        const listEl = document.getElementById("linear-steps-list");
        const countBadge = document.getElementById("linear-step-count");
        if (!listEl) return;

        const graph = this.linearGraph || this.exportNexusGraph();
        this.linearGraph = graph;
        const nodes = graph.nodes || [];

        // المشغل هو أول عقدة من نوع trigger
        const triggerNode = nodes.find(n => n.type === "trigger") || nodes[0];
        const nonTriggerNodes = nodes.filter(n => n !== triggerNode);

        if (countBadge) {
            countBadge.textContent = `${nonTriggerNodes.length} خطوات نشطة`;
        }

        const triggerTitleEl = document.getElementById("linear-trigger-title");
        if (triggerTitleEl && triggerNode) {
            triggerTitleEl.textContent = triggerNode.name || "بداية المسار";
        }

        if (nonTriggerNodes.length === 0) {
            listEl.innerHTML = `
                <div class="p-8 text-center bg-base-200/30 rounded-3xl border border-dashed border-base-content/15">
                    <p class="text-xs text-base-content/60 font-medium">لم يتم إضافة أي خطوات إجرائية بعد.</p>
                    <p class="text-[11px] text-base-content/40 mt-1">اضغط على زر "إضافة خطوة جديدة للمسار" أدناه للبدء.</p>
                </div>
            `;
            return;
        }

        let html = "";
        nonTriggerNodes.forEach((node, index) => {
            const stepNum = index + 2; // #1 هو التريجر
            const type = node.type || "action";
            const cfg = node.config || {};
            const act = cfg.action || node.action || "";

            let iconColor = "text-emerald-500 bg-emerald-500/10";
            let typeLabel = "إجراء (Action)";
            let badgeClass = "badge-success";
            let summaryText = "";

            if (type === "condition") {
                iconColor = "text-amber-500 bg-amber-500/10";
                typeLabel = "فحص شرطي (Condition)";
                badgeClass = "badge-warning";
                summaryText = `الشرط: ${escWfHtml(cfg.field || 'stage')} ${escWfHtml(cfg.operator || 'equals')} "${escWfHtml(cfg.value || '')}"`;
            } else if (type === "delay") {
                iconColor = "text-sky-500 bg-sky-500/10";
                typeLabel = "انتظار (Delay)";
                badgeClass = "badge-info";
                summaryText = `مدة التأخير: ${escWfHtml(cfg.minutes || 60)} دقيقة`;
            } else {
                if (act === "send_email") {
                    summaryText = `إرسال بريد إلى: ${escWfHtml(cfg.to_email || cfg.recipient || cfg.to || '{{contact.email}}')}`;
                } else if (act === "send_whatsapp") {
                    summaryText = `واتساب إلى: ${escWfHtml(cfg.phone || '{{contact.phone}}')}`;
                } else if (act === "create_deal") {
                    summaryText = `إنشاء صفقة: "${escWfHtml(cfg.title || 'صفقة جديدة')}" بقيمة ${escWfHtml(cfg.value || 0)} ر.س`;
                } else if (act === "create_ticket") {
                    summaryText = `تذكرة: "${escWfHtml(cfg.subject || 'تذكرة متابعة')}" [${escWfHtml(cfg.priority || 'medium')}]`;
                } else if (act === "update_contact_stage") {
                    summaryText = `نقل المرحلة إلى: <bdi dir="ltr" class="font-mono">${escWfHtml(cfg.stage || 'lead')}</bdi>`;
                } else if (act === "create_interaction") {
                    summaryText = `تسجيل نشاط: ${escWfHtml(cfg.summary || 'متابعة آلية')}`;
                } else if (act === "webhook") {
                    summaryText = `<bdi dir="ltr" class="font-mono">${escWfHtml(cfg.method || 'POST')} ${escWfHtml(cfg.url || '')}</bdi>`;
                } else {
                    summaryText = `الإجراء: ${escWfHtml(act || node.name)}`;
                }
            }

            const isFirst = index === 0;
            const isLast = index === nonTriggerNodes.length - 1;
            const safeId = escWfHtml(node.id);

            html += `
                <div class="group relative bg-base-100 rounded-3xl p-4 sm:p-5 border border-base-300 shadow-xs hover:border-primary/40 hover:shadow-md transition-all">
                    <div class="flex items-start justify-between gap-3">
                        <div class="flex items-start gap-3.5 min-w-0">
                            <div class="w-10 h-10 rounded-2xl ${iconColor} flex items-center justify-center shrink-0 mt-0.5 shadow-inner">
                                <svg class="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.75" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
                                </svg>
                            </div>
                            <div class="min-w-0">
                                <div class="flex items-center gap-2 flex-wrap">
                                    <span class="badge ${badgeClass} badge-outline badge-xs font-bold">${typeLabel}</span>
                                    <bdi dir="ltr" class="text-xs font-mono text-base-content/50">#${stepNum}</bdi>
                                </div>
                                <h4 class="font-bold text-sm text-base-content mt-1">${escWfHtml(node.name || type)}</h4>
                                <p class="text-xs text-base-content/70 mt-1 truncate">${summaryText}</p>
                            </div>
                        </div>

                        <!-- أدوات ترتيب وحذف الخطوة -->
                        <div class="flex items-center gap-1">
                            <button type="button"
                                    class="btn btn-ghost btn-xs btn-square text-base-content/50 hover:text-base-content ${isFirst ? 'opacity-30 pointer-events-none' : ''}"
                                    title="تحريك لأعلى"
                                    onclick="window.workflowBuilder.moveLinearStep('${safeId}', -1)">
                                <svg class="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 15l7-7 7 7"/></svg>
                            </button>
                            <button type="button"
                                    class="btn btn-ghost btn-xs btn-square text-base-content/50 hover:text-base-content ${isLast ? 'opacity-30 pointer-events-none' : ''}"
                                    title="تحريك لأسفل"
                                    onclick="window.workflowBuilder.moveLinearStep('${safeId}', 1)">
                                <svg class="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"/></svg>
                            </button>
                            <button type="button"
                                    class="btn btn-ghost btn-xs text-primary font-bold gap-1 rounded-xl"
                                    onclick="window.workflowBuilder.openLinearEditModal('${safeId}')">
                                <svg class="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z"/></svg>
                                <span>تعديل</span>
                            </button>
                            <button type="button"
                                    class="btn btn-ghost btn-xs text-error font-bold gap-1 rounded-xl hover:bg-error/10"
                                    onclick="window.workflowBuilder.deleteLinearStep('${safeId}')">
                                <svg class="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"/></svg>
                            </button>
                        </div>
                    </div>
                </div>
            `;

            if (!isLast) {
                html += `
                    <div class="flex justify-center -my-3">
                        <div class="flex flex-col items-center">
                            <div class="w-0.5 h-5 bg-base-content/20"></div>
                            <svg class="w-3 h-3 text-base-content/30" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7" />
                            </svg>
                        </div>
                    </div>
                `;
            }
        });

        listEl.innerHTML = html;
    }

    addLinearStep(type, action = "") {
        const graph = this.linearGraph || this.exportNexusGraph();
        const nodes = graph.nodes || [];

        const newId = `node_${Date.now()}`;
        let title = "خطوة جديدة";
        let config = {};

        if (type === "action") {
            config = { action: action };
            if (action === "send_email") {
                title = "إرسال بريد إلكتروني";
                config.to_email = "{{contact.email}}";
                config.subject = "متابعة من فريق المبيعات";
                config.body = "مرحباً {{contact.name}}، شكراً لاهتمامك بخدماتنا.";
            } else if (action === "send_whatsapp") {
                title = "إرسال واتساب";
                config.phone = "{{contact.phone}}";
                config.message = "مرحباً {{contact.name}}";
            } else if (action === "create_deal") {
                title = "إنشاء صفقة";
                config.title = "صفقة جديدة - {{contact.name}}";
                config.value = 10000;
                config.stage = "lead";
            } else if (action === "create_ticket") {
                title = "إنشاء تذكرة";
                config.subject = "تذكرة ترحيبية";
                config.priority = "medium";
            } else if (action === "update_contact_stage") {
                title = "تحديث مرحلة العميل";
                config.stage = "qualified";
            } else if (action === "create_interaction") {
                title = "تسجيل تفاعل ونشاط";
                config.summary = "متابعة آلية للعميل";
                config.details = "تم تسجيل هذا التفاعل تلقائياً عبر مسار العمل.";
            } else if (action === "webhook") {
                title = "استدعاء Webhook خارجي";
                config.url = "https://api.example.com/webhook";
                config.method = "POST";
            }
        } else if (type === "delay") {
            title = "انتظار زمني";
            config = { minutes: 60 };
        } else if (type === "condition") {
            title = "فحص شرطي";
            config = { field: "contact.stage", operator: "==", value: "qualified" };
        }

        const newNode = {
            id: newId,
            type: type,
            name: title,
            config: config,
            position: { x: 150 + (nodes.length * 260), y: 180 },
            next: null
        };

        nodes.push(newNode);
        graph.nodes = nodes;
        this.rebuildLinearConnections(graph);
        this.linearGraph = graph;

        this.renderLinearSteps();
        this.showToast(`تمت إضافة خطوة "${title}" بنجاح`, "success");
    }

    rebuildLinearConnections(graph) {
        const conns = [];
        const nodes = graph.nodes || [];
        // ضمان وجود عقدة المشغل في البداية وعدم توجيه أي رابط داخل إليها
        const trigIdx = nodes.findIndex(n => n.type === "trigger");
        if (trigIdx > 0) {
            const [trig] = nodes.splice(trigIdx, 1);
            nodes.unshift(trig);
        }
        const idxMap = new Map();
        nodes.forEach((n, idx) => idxMap.set(n.id, idx));

        const isForwardTarget = (fromIdx, targetId) => {
            if (!targetId || !idxMap.has(targetId)) return false;
            return idxMap.get(targetId) > fromIdx;
        };

        // حصر العقد المستهدفة لفرع False حتى لا نربط فرع True تلقائياً بفرع False المتعارض معه
        const falseBranchTargets = new Set();
        nodes.forEach(n => {
            if (n.type === "condition" && n.on_false) {
                falseBranchTargets.add(n.on_false);
            }
        });

        for (let i = 0; i < nodes.length - 1; i++) {
            const curr = nodes[i];
            const next = nodes[i + 1];
            if (next.type === "trigger") continue;

            if (curr.type === "condition") {
                if (!isForwardTarget(i, curr.on_true)) {
                    curr.on_true = next.id;
                }
                if (curr.on_true) {
                    conns.push({
                        from: curr.id,
                        to: curr.on_true,
                        output_index: 0,
                        input_index: 0
                    });
                }
                if (curr.on_false && (!isForwardTarget(i, curr.on_false) || curr.on_false === curr.on_true)) {
                    curr.on_false = null;
                }
                if (curr.on_false) {
                    conns.push({
                        from: curr.id,
                        to: curr.on_false,
                        output_index: 1,
                        input_index: 0
                    });
                }
            } else {
                // إذا كانت العقدة التالية هدفاً حصرياً لفرع False، فلا تدمج الفرعين تسلسلياً
                if (falseBranchTargets.has(next.id)) {
                    curr.next = null;
                    continue;
                }
                curr.next = next.id;
                conns.push({
                    from: curr.id,
                    to: next.id,
                    output_index: 0,
                    input_index: 0
                });
            }
        }
        if (nodes.length > 0) {
            const last = nodes[nodes.length - 1];
            if (last.type === "condition") {
                last.on_true = null;
                last.on_false = null;
            } else {
                last.next = null;
            }
        }
        graph.connections = conns;
    }

    moveLinearStep(nodeId, direction) {
        const graph = this.linearGraph || this.exportNexusGraph();
        const nodes = graph.nodes || [];
        const triggerNode = nodes.find(n => n.type === "trigger") || nodes[0];
        const nonTrigger = nodes.filter(n => n !== triggerNode);

        const idx = nonTrigger.findIndex(n => n.id === nodeId);
        if (idx < 0) return;

        const targetIdx = idx + direction;
        if (targetIdx < 0 || targetIdx >= nonTrigger.length) return;

        const temp = nonTrigger[idx];
        nonTrigger[idx] = nonTrigger[targetIdx];
        nonTrigger[targetIdx] = temp;

        graph.nodes = [triggerNode, ...nonTrigger];
        this.rebuildLinearConnections(graph);
        this.linearGraph = graph;
        this.renderLinearSteps();
    }

    deleteLinearStep(nodeId) {
        const graph = this.linearGraph || this.exportNexusGraph();
        graph.nodes = (graph.nodes || []).filter(n => n.id !== nodeId);
        graph.nodes.forEach(n => {
            if (n.next === nodeId) n.next = null;
            if (n.on_true === nodeId) n.on_true = null;
            if (n.on_false === nodeId) n.on_false = null;
        });
        this.rebuildLinearConnections(graph);
        this.linearGraph = graph;
        this.renderLinearSteps();
        this.showToast("تم حذف الخطوة من المسار", "info");
    }

    openLinearEditModal(nodeId) {
        const graph = this.linearGraph || this.exportNexusGraph();
        const node = (graph.nodes || []).find(n => n.id === nodeId);
        if (!node) return;

        const modal = document.getElementById("linear_step_edit_modal");
        const bodyEl = document.getElementById("linear-edit-modal-body");
        const titleEl = document.getElementById("linear-edit-modal-title");
        const saveBtn = document.getElementById("btn-linear-save-step");
        const deleteBtn = document.getElementById("btn-linear-delete-step");

        if (!modal || !bodyEl) return;

        if (titleEl) {
            titleEl.textContent = `تعديل الخطوة: ${node.name || node.type}`;
        }

        let fieldsHtml = `
            <div class="space-y-4">
                <div>
                    <label class="label py-0"><span class="label-text font-bold text-xs">عنوان الخطوة</span></label>
                    <input type="text" id="linear-cfg-title" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(node.name || '')}">
                </div>
        `;

        const cfg = node.config || {};
        const type = node.type || "action";

        if (type === "delay") {
            fieldsHtml += `
                <div>
                    <label class="label py-0"><span class="label-text font-bold text-xs">مدة التأخير (بالدقائق)</span></label>
                    <input type="number" id="linear-cfg-delay" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(cfg.minutes || 60)}">
                </div>
            `;
        } else if (type === "condition") {
            const normOpMap = { "equals": "==", "eq": "==", "not_equals": "!=", "neq": "!=", "gt": ">", "lt": "<", "gte": ">=", "lte": "<=", "in": "in_list" };
            const curOp = normOpMap[cfg.operator] || cfg.operator || "==";
            fieldsHtml += `
                <div>
                    <label class="label py-0"><span class="label-text font-bold text-xs">حقل المقارنة</span></label>
                    <input type="text" id="linear-cfg-field" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(cfg.field || 'contact.stage')}">
                </div>
                <div>
                    <label class="label py-0"><span class="label-text font-bold text-xs">المعامل المنطقي</span></label>
                    <select id="linear-cfg-op" class="select select-sm select-bordered w-full rounded-xl text-xs font-mono">
                        <option value="==" ${curOp === '==' ? 'selected' : ''}>== يساوي (Equal)</option>
                        <option value="!=" ${curOp === '!=' ? 'selected' : ''}>!= لا يساوي (Not Equal)</option>
                        <option value=">" ${curOp === '>' ? 'selected' : ''}>&gt; أكبر من (Greater)</option>
                        <option value="<" ${curOp === '<' ? 'selected' : ''}>&lt; أصغر من (Less)</option>
                        <option value=">=" ${curOp === '>=' ? 'selected' : ''}>&gt;= أكبر من أو يساوي (GTE)</option>
                        <option value="<=" ${curOp === '<=' ? 'selected' : ''}>&lt;= أصغر من أو يساوي (LTE)</option>
                        <option value="contains" ${curOp === 'contains' ? 'selected' : ''}>contains يحتوي على</option>
                        <option value="not_contains" ${curOp === 'not_contains' ? 'selected' : ''}>not_contains لا يحتوي على</option>
                        <option value="is_empty" ${curOp === 'is_empty' ? 'selected' : ''}>is_empty فارغ</option>
                        <option value="in_list" ${curOp === 'in_list' ? 'selected' : ''}>in_list ضمن قائمة</option>
                    </select>
                </div>
                <div>
                    <label class="label py-0"><span class="label-text font-bold text-xs">القيمة المستهدفة</span></label>
                    <input type="text" id="linear-cfg-val" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(cfg.value !== undefined ? cfg.value : '')}">
                </div>
            `;
        } else {
            const act = cfg.action || node.action || "";
            if (act === "send_email") {
                fieldsHtml += `
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">البريد المستلم</span></label>
                        <input type="text" id="linear-cfg-to" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(cfg.to_email || cfg.recipient || cfg.to || '{{contact.email}}')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان الرسالة</span></label>
                        <input type="text" id="linear-cfg-sub" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(cfg.subject || '')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">نص البريد</span></label>
                        <textarea id="linear-cfg-body" rows="3" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs">${escWfHtml(cfg.body || '')}</textarea>
                    </div>
                `;
            } else if (act === "send_whatsapp") {
                fieldsHtml += `
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">رقم الهاتف المستلم</span></label>
                        <input type="text" id="linear-cfg-phone" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(cfg.phone || '{{contact.phone}}')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">نص الرسالة</span></label>
                        <textarea id="linear-cfg-body" rows="3" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs">${escWfHtml(cfg.message || cfg.body || (cfg.template ? ('قالب: ' + cfg.template) : ''))}</textarea>
                    </div>
                `;
            } else if (act === "create_deal") {
                const curStage = String(cfg.stage || "lead").toLowerCase();
                fieldsHtml += `
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان الصفقة</span></label>
                        <input type="text" id="linear-cfg-sub" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(cfg.title || '')}">
                    </div>
                    <div class="grid grid-cols-2 gap-2">
                        <div>
                            <label class="label py-0"><span class="label-text font-bold text-xs">قيمة الصفقة (ر.س)</span></label>
                            <input type="number" id="linear-cfg-val" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(cfg.value || 0)}" min="0">
                        </div>
                        <div>
                            <label class="label py-0"><span class="label-text font-bold text-xs">الاحتمالية (%)</span></label>
                            <input type="number" id="linear-cfg-prob" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(cfg.probability !== undefined ? cfg.probability : 50)}" min="0" max="100">
                        </div>
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">مرحلة الكانبان</span></label>
                        <select id="linear-cfg-deal-stage" class="select select-sm select-bordered w-full rounded-xl text-xs">
                            <option value="lead" ${curStage === 'lead' ? 'selected' : ''}>عميل محتمل (Lead)</option>
                            <option value="qualified" ${curStage === 'qualified' ? 'selected' : ''}>مؤهل (Qualified)</option>
                            <option value="proposal" ${curStage === 'proposal' ? 'selected' : ''}>تقديم عرض (Proposal)</option>
                            <option value="negotiation" ${curStage === 'negotiation' ? 'selected' : ''}>تفاوض (Negotiation)</option>
                            <option value="won" ${curStage === 'won' ? 'selected' : ''}>صفقة ناجحة (Won)</option>
                            <option value="lost" ${curStage === 'lost' ? 'selected' : ''}>صفقة خاسرة (Lost)</option>
                        </select>
                    </div>
                `;
            } else if (act === "create_ticket") {
                const curPrio = String(cfg.priority || "medium").toLowerCase();
                fieldsHtml += `
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">موضوع التذكرة</span></label>
                        <input type="text" id="linear-cfg-sub" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(cfg.subject || '')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">الأولوية</span></label>
                        <select id="linear-cfg-op" class="select select-sm select-bordered w-full rounded-xl text-xs">
                            <option value="low" ${curPrio === 'low' ? 'selected' : ''}>منخفضة (Low)</option>
                            <option value="medium" ${curPrio === 'medium' ? 'selected' : ''}>متوسطة (Medium)</option>
                            <option value="high" ${curPrio === 'high' ? 'selected' : ''}>عالية (High)</option>
                            <option value="urgent" ${curPrio === 'urgent' ? 'selected' : ''}>حرجة (Urgent)</option>
                        </select>
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">تفاصيل التذكرة</span></label>
                        <textarea id="linear-cfg-body" rows="2" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs">${escWfHtml(cfg.description || '')}</textarea>
                    </div>
                `;
            } else if (act === "update_contact_stage") {
                const curStg = String(cfg.stage || "qualified").toLowerCase();
                fieldsHtml += `
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">المرحلة الجديدة</span></label>
                        <select id="linear-cfg-op" class="select select-sm select-bordered w-full rounded-xl text-xs">
                            <option value="lead" ${curStg === 'lead' ? 'selected' : ''}>Lead</option>
                            <option value="qualified" ${curStg === 'qualified' ? 'selected' : ''}>Qualified</option>
                            <option value="proposal" ${curStg === 'proposal' ? 'selected' : ''}>Proposal</option>
                            <option value="negotiation" ${curStg === 'negotiation' ? 'selected' : ''}>Negotiation</option>
                            <option value="won" ${curStg === 'won' ? 'selected' : ''}>Won</option>
                            <option value="lost" ${curStg === 'lost' ? 'selected' : ''}>Lost</option>
                        </select>
                    </div>
                `;
            } else if (act === "create_interaction") {
                fieldsHtml += `
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">عنوان النشاط / التفاعل</span></label>
                        <input type="text" id="linear-cfg-sub" class="input input-sm input-bordered w-full rounded-xl text-xs" value="${escWfHtml(cfg.summary || 'متابعة آلية')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">تفاصيل النشاط</span></label>
                        <textarea id="linear-cfg-body" rows="3" class="textarea textarea-bordered textarea-sm w-full rounded-xl text-xs">${escWfHtml(cfg.details || cfg.raw_text || '')}</textarea>
                    </div>
                `;
            } else if (act === "webhook") {
                const curMethod = String(cfg.method || "POST").toUpperCase();
                fieldsHtml += `
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">رابط الـ Webhook</span></label>
                        <input type="url" id="linear-cfg-to" class="input input-sm input-bordered w-full rounded-xl text-xs font-mono" value="${escWfHtml(cfg.url || 'https://api.example.com/webhook')}">
                    </div>
                    <div>
                        <label class="label py-0"><span class="label-text font-bold text-xs">طريقة الطلب (Method)</span></label>
                        <select id="linear-cfg-op" class="select select-sm select-bordered w-full rounded-xl text-xs font-mono">
                            <option value="POST" ${curMethod === 'POST' ? 'selected' : ''}>POST</option>
                            <option value="GET" ${curMethod === 'GET' ? 'selected' : ''}>GET</option>
                            <option value="PUT" ${curMethod === 'PUT' ? 'selected' : ''}>PUT</option>
                            <option value="PATCH" ${curMethod === 'PATCH' ? 'selected' : ''}>PATCH</option>
                        </select>
                    </div>
                `;
            }
        }

        fieldsHtml += `</div>`;
        bodyEl.innerHTML = fieldsHtml;

        saveBtn.onclick = () => {
            const titleInput = document.getElementById("linear-cfg-title");
            if (titleInput && titleInput.value.trim()) {
                node.name = titleInput.value.trim();
            }

            if (type === "delay") {
                const dInput = document.getElementById("linear-cfg-delay");
                if (dInput) node.config.minutes = parseInt(dInput.value) || 60;
            } else if (type === "condition") {
                const fInput = document.getElementById("linear-cfg-field");
                const opInput = document.getElementById("linear-cfg-op");
                const vInput = document.getElementById("linear-cfg-val");
                if (fInput) node.config.field = fInput.value.trim();
                if (opInput) node.config.operator = opInput.value;
                if (vInput) node.config.value = vInput.value.trim();
            } else {
                const toInput = document.getElementById("linear-cfg-to");
                const subInput = document.getElementById("linear-cfg-sub");
                const bodyInput = document.getElementById("linear-cfg-body");
                const phoneInput = document.getElementById("linear-cfg-phone");
                const valInput = document.getElementById("linear-cfg-val");
                const probInput = document.getElementById("linear-cfg-prob");
                const dealStageInput = document.getElementById("linear-cfg-deal-stage");
                const opInput = document.getElementById("linear-cfg-op");
                const act = node.config.action || node.action || "";
                node.config.action = act;

                if (toInput) {
                    if (act === "webhook") node.config.url = toInput.value.trim();
                    else {
                        node.config.to_email = toInput.value.trim();
                        delete node.config.recipient;
                    }
                }
                if (subInput) {
                    if (act === "create_deal") node.config.title = subInput.value.trim();
                    else if (act === "create_interaction") node.config.summary = subInput.value.trim();
                    else node.config.subject = subInput.value.trim();
                }
                if (bodyInput) {
                    if (act === "send_whatsapp") node.config.message = bodyInput.value.trim();
                    else if (act === "create_ticket") node.config.description = bodyInput.value.trim();
                    else if (act === "create_interaction") node.config.details = bodyInput.value.trim();
                    else node.config.body = bodyInput.value.trim();
                }
                if (phoneInput) node.config.phone = phoneInput.value.trim();
                if (valInput) node.config.value = parseFloat(valInput.value) || 0;
                if (probInput) node.config.probability = parseInt(probInput.value, 10) || 50;
                if (dealStageInput) node.config.stage = dealStageInput.value;
                if (opInput) {
                    if (act === "create_ticket") node.config.priority = opInput.value;
                    else if (act === "update_contact_stage") node.config.stage = opInput.value;
                    else if (act === "webhook") node.config.method = opInput.value;
                }
            }

            modal.close();
            this.renderLinearSteps();
            this.showToast("تم تحديث إعدادات الخطوة بنجاح", "success");
        };

        deleteBtn.onclick = () => {
            modal.close();
            this.deleteLinearStep(node.id);
        };

        modal.showModal();
    }

    showToast(message, type = "info") {
        document.dispatchEvent(new CustomEvent("showToast", {
            detail: { message: message, type: type }
        }));
    }
}

window.NexusWorkflowBuilder = NexusWorkflowBuilder;

// التهيئة التلقائية فور تحميل الصفحة
document.addEventListener("DOMContentLoaded", () => {
    const dataEl = document.getElementById("workflow-builder-data");
    const container = document.getElementById("drawflow");
    if (dataEl && container) {
        const workflowId = dataEl.getAttribute("data-workflow-id");
        let initialGraph = null;
        try {
            const rawJson = dataEl.getAttribute("data-graph");
            if (rawJson && rawJson !== "None" && rawJson !== "null") {
                initialGraph = JSON.parse(rawJson);
            }
        } catch (e) {
            console.error("Failed to parse initial workflow graph:", e);
        }
        window.workflowBuilder = new NexusWorkflowBuilder("drawflow", workflowId, initialGraph);
        window.editor = window.workflowBuilder.editor;
    }
});
