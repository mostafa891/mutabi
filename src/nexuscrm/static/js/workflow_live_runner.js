/**
 * =============================================================================
 * NexusCRM — Archify Live Workflow Runner & Playback Controller
 * يتولى محاكاة مسار التنفيذ اللحظي وتلوين العقد والتحكم في الخطوات الزمنية
 * =============================================================================
 */

(function () {
    let editor = null;
    let currentStepIndex = 0;
    let isPlaying = false;
    let playInterval = null;
    let stepLogsRef = [];
    const nexusIdToDfId = new Map();

    function escLiveHtml(value) {
        return String(value ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function resolveNodeElement(nexusNodeId) {
        const raw = String(nexusNodeId || '');
        const mapped = nexusIdToDfId.get(raw) || raw.replace(/^node_/, '');
        return (
            document.getElementById(`node-${mapped}`) ||
            document.getElementById(`node-${raw}`) ||
            document.querySelector(`[data-nexus-node-id="${CSS.escape(raw)}"]`)
        );
    }

    function initLiveRunner() {
        const dataEl = document.getElementById('live-runner-data');
        const container = document.getElementById('drawflow-live-canvas');
        if (!dataEl || !container || typeof Drawflow === 'undefined') return;

        let graphData = {};
        let stepLogs = [];
        try {
            graphData = JSON.parse(dataEl.dataset.graph || '{}');
            stepLogs = JSON.parse(dataEl.dataset.stepLogs || '[]');
        } catch (e) {
            console.error('Error parsing live runner data:', e);
            return;
        }
        stepLogsRef = stepLogs;

        // 1. تهيئة الكانفاس بوضع القراءة والعرض فقط (View Mode)
        editor = new Drawflow(container);
        editor.reroute = false;
        editor.editor_mode = 'view';
        editor.start();

        // 2. تحميل الرسم البياني (Drawflow Format أو الصيغة القياسية)
        if (graphData && graphData.drawflow && graphData.drawflow.Home) {
            editor.import(graphData);
            const dfNodes = (graphData.drawflow.Home && graphData.drawflow.Home.data) || {};
            Object.keys(dfNodes).forEach(dfKey => {
                nexusIdToDfId.set(`node_${dfKey}`, String(dfKey));
                nexusIdToDfId.set(String(dfKey), String(dfKey));
            });
        } else if (graphData && graphData.nodes) {
            loadStandardNodesToDrawflow(editor, graphData);
        }

        // ربط النقر على العقد لعرض تفاصيل الخطوة
        editor.on('nodeSelected', (dfId) => {
            const matchIdx = stepLogsRef.findIndex(s => {
                const raw = String(s.node_id || '');
                const mapped = nexusIdToDfId.get(raw) || raw.replace(/^node_/, '');
                return String(mapped) === String(dfId) || raw === String(dfId);
            });
            if (matchIdx >= 0) {
                currentStepIndex = matchIdx;
                highlightSingleStep(stepLogsRef, matchIdx);
                const counterEl = document.getElementById('step-counter-text');
                if (counterEl) {
                    counterEl.textContent = `خطوة ${matchIdx + 1} من ${stepLogsRef.length}`;
                }
            }
        });

        // 3. تطبيق أنماط الحالات على جميع العقد والوصلات
        applyExecutionStates(stepLogs);

        // 4. ربط أزرار التحكم في التشغيل (Playback Controls)
        setupPlaybackControls(stepLogs);
    }

    function loadStandardNodesToDrawflow(ed, graph) {
        const nodes = graph.nodes || [];
        nexusIdToDfId.clear();

        nodes.forEach((n, idx) => {
            const posX = (n.position && n.position.x !== undefined) ? n.position.x : (n.pos_x !== undefined ? n.pos_x : (100 + (idx % 3) * 280));
            const posY = (n.position && n.position.y !== undefined) ? n.position.y : (n.pos_y !== undefined ? n.pos_y : (140 + Math.floor(idx / 3) * 140));
            const nType = n.type || 'action';
            const nClass = `node-${nType}`;
            const html = `
                <div class="drawflow-node-content h-full flex flex-col justify-between" dir="rtl">
                    <div class="drawflow-node-header flex items-center justify-between">
                        <span class="truncate text-xs font-bold">${escLiveHtml(n.name || n.id)}</span>
                    </div>
                    <div class="drawflow-node-body text-[11px] text-base-content/70">
                        <bdi dir="ltr" class="font-mono text-[10px] truncate">${escLiveHtml(nType)}${n.config && n.config.action ? ' · ' + escLiveHtml(n.config.action) : ''}</bdi>
                    </div>
                </div>
            `;
            const dfId = ed.addNode(n.name || n.id, nType === 'trigger' ? 0 : 1, nType === 'condition' ? 2 : 1, posX, posY, nClass, n.config || n.data || {}, html);
            if (n.id !== undefined && n.id !== null) {
                nexusIdToDfId.set(String(n.id), String(dfId));
                const nodeEl = document.getElementById(`node-${dfId}`);
                if (nodeEl) nodeEl.setAttribute('data-nexus-node-id', String(n.id));
            }
        });

        const added = new Set();
        const addWire = (fromRaw, toRaw, outPort) => {
            const f = nexusIdToDfId.get(String(fromRaw));
            const t = nexusIdToDfId.get(String(toRaw));
            if (!f || !t || f === t) return;
            const key = `${f}:${outPort}->${t}`;
            if (added.has(key)) return;
            try {
                ed.addConnection(f, t, outPort, 'input_1');
                added.add(key);
            } catch (err) {
                // ignore
            }
        };

        (graph.connections || []).forEach(c => {
            addWire(c.from, c.to, c.output_index === 1 ? 'output_2' : 'output_1');
        });
        nodes.forEach(n => {
            if (n.next) addWire(n.id, n.next, 'output_1');
            if (n.on_true) addWire(n.id, n.on_true, 'output_1');
            if (n.on_false) addWire(n.id, n.on_false, 'output_2');
        });

        setTimeout(() => {
            nexusIdToDfId.forEach(dfId => {
                try { ed.updateConnectionNodes(`node-${dfId}`); } catch (e) { /* ignore */ }
            });
        }, 60);
    }

    function applyExecutionStates(stepLogs) {
        if (!stepLogs || stepLogs.length === 0) return;

        // مسح الحالات السابقة
        document.querySelectorAll('.drawflow-node').forEach(el => {
            el.classList.remove('flow-node-success', 'flow-node-failed', 'flow-node-executing', 'flow-node-waiting');
        });
        document.querySelectorAll('.main-path').forEach(el => {
            el.classList.remove('flow-connection-active', 'flow-connection-success', 'flow-connection-failed');
        });

        // تلوين كل خطوة نُفذت
        stepLogs.forEach((step) => {
            const nodeEl = resolveNodeElement(step.node_id);
            if (nodeEl) {
                if (step.status === 'success') {
                    nodeEl.classList.add('flow-node-success');
                } else if (step.status === 'failed') {
                    nodeEl.classList.add('flow-node-failed');
                } else if (step.status === 'waiting') {
                    nodeEl.classList.add('flow-node-waiting');
                }
            }
        });

        // تفعيل حركة المسار (Animated SVG Connection) بين الخطوات
        const paths = document.querySelectorAll('.drawflow .connection .main-path');
        paths.forEach(p => p.classList.add('flow-connection-active'));

        // تحديد العقدة الحالية المعروضة في اللوحة الجانبية
        updateActiveStepCard(stepLogs[currentStepIndex]);
    }

    function setupPlaybackControls(stepLogs) {
        const btnNext = document.getElementById('btn-step-next');
        const btnPrev = document.getElementById('btn-step-prev');
        const btnPlay = document.getElementById('btn-step-play');
        const counterEl = document.getElementById('step-counter-text');

        function updateCounter() {
            if (counterEl) {
                const total = stepLogs.length;
                const current = total > 0 ? (currentStepIndex + 1) : 0;
                counterEl.textContent = `خطوة ${current} من ${total}`;
            }
        }

        if (btnNext) {
            btnNext.addEventListener('click', () => {
                if (currentStepIndex < stepLogs.length - 1) {
                    currentStepIndex++;
                    highlightSingleStep(stepLogs, currentStepIndex);
                    updateCounter();
                }
            });
        }

        if (btnPrev) {
            btnPrev.addEventListener('click', () => {
                if (currentStepIndex > 0) {
                    currentStepIndex--;
                    highlightSingleStep(stepLogs, currentStepIndex);
                    updateCounter();
                }
            });
        }

        if (btnPlay) {
            btnPlay.addEventListener('click', () => {
                if (isPlaying) {
                    clearInterval(playInterval);
                    isPlaying = false;
                    btnPlay.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5 inline-block me-1.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M14.752 11.168l-3.197-2.132A1 1 0 0010 9.87v4.263a1 1 0 001.555.832l3.197-2.132a1 1 0 000-1.664z"/><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/></svg> تشغيل المحاكاة';
                } else {
                    if (stepLogs.length === 0) return;
                    isPlaying = true;
                    btnPlay.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5 inline-block me-1.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 9v6m4-6v6m7-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg> إيقاف مؤقت';
                    if (currentStepIndex >= stepLogs.length - 1) {
                        currentStepIndex = 0;
                        highlightSingleStep(stepLogs, currentStepIndex);
                        updateCounter();
                    }
                    playInterval = setInterval(() => {
                        if (currentStepIndex < stepLogs.length - 1) {
                            currentStepIndex++;
                            highlightSingleStep(stepLogs, currentStepIndex);
                            updateCounter();
                        } else {
                            clearInterval(playInterval);
                            isPlaying = false;
                            btnPlay.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5 inline-block me-1.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg> إعادة العرض';
                        }
                    }, 1200);
                }
            });
        }

        updateCounter();
    }

    function highlightSingleStep(stepLogs, idx) {
        const step = stepLogs[idx];
        if (!step) return;

        document.querySelectorAll('.drawflow-node').forEach(el => el.classList.remove('flow-node-executing'));
        const nodeEl = resolveNodeElement(step.node_id);
        if (nodeEl) {
            nodeEl.classList.add('flow-node-executing');
            nodeEl.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
        }
        updateActiveStepCard(step);
    }

    function updateActiveStepCard(step) {
        const panel = document.getElementById('live-step-inspector');
        if (!panel || !step) return;

        const actionName = escLiveHtml(step.action_name || step.node_type || 'خطوة مسار');
        let statusBadge = '<span class="badge badge-ghost badge-sm font-bold">غير معروف</span>';
        if (step.status === 'success') {
            statusBadge = '<span class="badge badge-success badge-sm font-bold">اكتملت بنجاح</span>';
        } else if (step.status === 'skipped') {
            statusBadge = '<span class="badge badge-ghost badge-sm font-bold">متخطاة</span>';
        } else if (step.status === 'waiting') {
            statusBadge = '<span class="badge badge-warning badge-sm font-bold">معلقة (انتظار)</span>';
        } else if (step.status === 'failed') {
            statusBadge = '<span class="badge badge-error badge-sm font-bold">فشلت</span>';
        }

        panel.innerHTML = `
            <div class="space-y-3 p-4 bg-base-100 rounded-2xl border border-base-content/10 shadow-xs">
                <div class="flex items-center justify-between gap-2">
                    <bdi dir="ltr" class="text-xs font-mono text-base-content/50">#${escLiveHtml(step.node_id)}</bdi>
                    ${statusBadge}
                </div>
                <h4 class="font-bold text-sm text-base-content">${actionName}</h4>
                <div class="text-[11px] text-base-content/60 space-y-1">
                    <div>نوع العقدة: <bdi dir="ltr" class="font-mono font-bold text-primary">${escLiveHtml(step.node_type)}</bdi></div>
                    <div>زمن التنفيذ: <bdi dir="ltr" class="font-mono">${escLiveHtml(step.created_at || 'لحظي')}</bdi></div>
                </div>
                ${step.error_message ? `<div class="alert alert-error text-xs py-2 rounded-xl">${escLiveHtml(step.error_message)}</div>` : ''}
                <div class="pt-2 border-t border-base-200">
                    <span class="text-[10px] font-bold text-base-content/50 block mb-1">المدخلات والمخرجات (<bdi dir="ltr" class="font-mono">Payload</bdi>):</span>
                    <pre dir="ltr" class="bg-base-200/60 p-2.5 rounded-xl text-[10px] font-mono overflow-x-auto max-h-36 text-left">${escLiveHtml(JSON.stringify(step.output_data || step.input_data || {}, null, 2))}</pre>
                </div>
            </div>
        `;
    }

    document.addEventListener('DOMContentLoaded', initLiveRunner);
})();
