"""
core/knowledge_graph_ui.py
피루 개인 지식 금고 인터랙티브 지식 그래프 뷰어 HTML UI (/knowledge/graph)
- 외부 CDN 의존성 없이 순수 HTML5 Canvas + 물리 시뮬레이션(Force-Directed Layout)으로 동작합니다.
- 노드 드래그, 키워드/태그 검색 하이라이트, 노드 클릭 시 우측 미리보기 & 연관 노트 탐색을 지원합니다.
"""

KNOWLEDGE_GRAPH_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>피루 지식 그래프 (Knowledge Graph)</title>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Malgun Gothic', -apple-system, BlinkMacSystemFont, sans-serif; }
        body { background: #0d1117; color: #c9d1d9; height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
        header {
            background: #161b22; border-bottom: 1px solid #30363d; padding: 12px 20px;
            display: flex; align-items: center; justify-content: space-between; gap: 12px;
        }
        header h1 { font-size: 1.05rem; color: #58a6ff; display: flex; align-items: center; gap: 8px; }
        .controls { display: flex; align-items: center; gap: 8px; }
        .controls input {
            background: #0d1117; color: #c9d1d9; border: 1px solid #30363d; border-radius: 6px;
            padding: 6px 12px; font-size: 0.85rem; width: 220px;
        }
        .btn {
            background: #21262d; color: #c9d1d9; border: 1px solid #30363d; border-radius: 6px;
            padding: 6px 12px; font-size: 0.82rem; cursor: pointer; text-decoration: none;
        }
        .btn:hover { background: #30363d; }
        .layout { flex: 1; display: flex; min-height: 0; }
        #canvas-wrap { flex: 1; position: relative; overflow: hidden; }
        canvas { width: 100%; height: 100%; display: block; cursor: grab; }
        canvas:active { cursor: grabbing; }
        .stats-pill {
            position: absolute; bottom: 14px; left: 16px; background: rgba(22,27,34,0.9);
            border: 1px solid #30363d; border-radius: 8px; padding: 6px 12px; font-size: 0.8rem; color: #8b949e;
        }
        aside {
            width: 340px; background: #161b22; border-left: 1px solid #30363d;
            padding: 16px; overflow-y: auto; display: flex; flex-direction: column; gap: 14px;
        }
        .card-title { font-size: 1rem; font-weight: 700; color: #f0f6fc; word-break: break-word; }
        .meta { font-size: 0.78rem; color: #8b949e; }
        .tag-list { display: flex; flex-wrap: wrap; gap: 6px; }
        .tag { background: rgba(88,166,255,0.15); color: #79c0ff; padding: 2px 8px; border-radius: 12px; font-size: 0.76rem; }
        .preview {
            background: #0d1117; border: 1px solid #30363d; border-radius: 8px; padding: 12px;
            font-size: 0.83rem; line-height: 1.55; white-space: pre-wrap; color: #c9d1d9;
        }
        .rel-item {
            background: #0d1117; border: 1px solid #30363d; border-radius: 8px; padding: 8px 10px;
            cursor: pointer; margin-bottom: 6px; transition: border-color 0.15s;
        }
        .rel-item:hover { border-color: #58a6ff; }
        .rel-name { font-size: 0.85rem; color: #58a6ff; font-weight: 600; }
        .rel-reason { font-size: 0.75rem; color: #8b949e; margin-top: 2px; }
        .empty-hint { color: #8b949e; font-size: 0.86rem; line-height: 1.6; }
    </style>
</head>
<body>
    <header>
        <h1>🕸️ 피루 지식 그래프 <span style="font-size:0.78rem;color:#8b949e;font-weight:400;">data/knowledge/</span></h1>
        <div class="controls">
            <input type="text" id="filter-input" placeholder="노트 제목 또는 #태그 필터...">
            <button class="btn" id="reload-btn">🔄 새로고침</button>
            <a class="btn" href="/">💬 채팅으로 돌아가기</a>
        </div>
    </header>
    <div class="layout">
        <div id="canvas-wrap">
            <canvas id="graph-canvas"></canvas>
            <div class="stats-pill" id="stats-pill">불러오는 중...</div>
        </div>
        <aside id="detail-panel">
            <div class="empty-hint">
                노트를 클릭하면 태그, 내용 미리보기, 그리고 의미 유사도·공통 태그로 연결된 연관 노트를 확인할 수 있습니다.<br><br>
                노드를 마우스로 드래그해 배치할 수도 있습니다.
            </div>
        </aside>
    </div>

    <script>
        const canvas = document.getElementById("graph-canvas");
        const ctx = canvas.getContext("2d");
        const filterInput = document.getElementById("filter-input");
        const reloadBtn = document.getElementById("reload-btn");
        const statsPill = document.getElementById("stats-pill");
        const detailPanel = document.getElementById("detail-panel");

        const urlToken = new URLSearchParams(window.location.search).get("token") || "";
        const authHeaders = urlToken ? { "Authorization": `Bearer ${urlToken}` } : {};

        let nodes = [];
        let edges = [];
        let nodeMap = {};
        let selectedId = null;
        let draggingNode = null;
        let width = 800, height = 600;

        function resize() {
            const rect = canvas.parentElement.getBoundingClientRect();
            width = rect.width;
            height = rect.height;
            canvas.width = width * window.devicePixelRatio;
            canvas.height = height * window.devicePixelRatio;
            ctx.setTransform(window.devicePixelRatio, 0, 0, window.devicePixelRatio, 0, 0);
        }
        window.addEventListener("resize", resize);
        resize();

        function escapeHtml(s) {
            return String(s || "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
        }

        async function loadGraph() {
            statsPill.textContent = "지식 그래프 로딩 중...";
            try {
                const resp = await fetch("/knowledge/graph/data", { headers: authHeaders });
                const data = await resp.json();
                const cx = width / 2, cy = height / 2;
                const radius = Math.min(width, height) * 0.3;
                nodes = (data.nodes || []).map((n, i, arr) => {
                    const angle = (2 * Math.PI * i) / Math.max(1, arr.length);
                    return {
                        ...n,
                        x: cx + Math.cos(angle) * radius + (Math.random() - 0.5) * 30,
                        y: cy + Math.sin(angle) * radius + (Math.random() - 0.5) * 30,
                        vx: 0, vy: 0,
                        r: Math.min(26, 12 + Math.sqrt(n.chunk_count || 1) * 4)
                    };
                });
                nodeMap = {};
                nodes.forEach(n => nodeMap[n.id] = n);
                edges = data.edges || [];
                const st = data.stats || {};
                statsPill.textContent = `문서 ${st.node_count || 0}개 · 연결 ${st.edge_count || 0}개 · 모델: ${st.embedding_model || 'keyword'}`;
                if (nodes.length > 0 && !selectedId) {
                    selectNode(nodes[0].id);
                }
            } catch (e) {
                statsPill.textContent = "그래프 로드 실패: " + e.message;
            }
        }

        function selectNode(id) {
            selectedId = id;
            const n = nodeMap[id];
            if (!n) return;
            const connected = edges
                .filter(e => e.source === id || e.target === id)
                .map(e => ({
                    otherId: e.source === id ? e.target : e.source,
                    weight: e.weight,
                    reason: e.reason
                }))
                .sort((a, b) => b.weight - a.weight);

            const tagsHtml = (n.tags || []).map(t => `<span class="tag">#${escapeHtml(t)}</span>`).join("");
            const relHtml = connected.length
                ? connected.map(c => `
                    <div class="rel-item" onclick="selectNode('${escapeHtml(c.otherId)}')">
                        <div class="rel-name">📄 ${escapeHtml((nodeMap[c.otherId] || {}).label || c.otherId)}</div>
                        <div class="rel-reason">${escapeHtml(c.reason)}</div>
                    </div>`).join("")
                : `<div class="meta">아직 연결된 연관 노트가 없습니다. 비슷한 주제의 노트나 유튜브 아카이빙이 쌓이면 자동으로 연결됩니다.</div>`;

            detailPanel.innerHTML = `
                <div class="card-title">📄 ${escapeHtml(n.label)}</div>
                <div class="meta">파일: ${escapeHtml(n.id)} · 청크 ${n.chunk_count}개</div>
                <div class="tag-list">${tagsHtml || '<span class="meta">태그 없음</span>'}</div>
                <div>
                    <div class="meta" style="margin-bottom:6px;font-weight:600;color:#c9d1d9;">미리보기</div>
                    <div class="preview">${escapeHtml(n.preview)}</div>
                </div>
                <div>
                    <div class="meta" style="margin-bottom:6px;font-weight:600;color:#c9d1d9;">연관 노트 (${connected.length})</div>
                    ${relHtml}
                </div>
            `;
        }
        window.selectNode = selectNode;

        function tick() {
            const cx = width / 2, cy = height / 2;
            // 반발력 + 중심 인력
            for (let i = 0; i < nodes.length; i++) {
                const a = nodes[i];
                a.vx += (cx - a.x) * 0.002;
                a.vy += (cy - a.y) * 0.002;
                for (let j = i + 1; j < nodes.length; j++) {
                    const b = nodes[j];
                    let dx = a.x - b.x, dy = a.y - b.y;
                    let dist = Math.sqrt(dx * dx + dy * dy) || 1;
                    let force = 2600 / (dist * dist);
                    let fx = (dx / dist) * force, fy = (dy / dist) * force;
                    a.vx += fx; a.vy += fy;
                    b.vx -= fx; b.vy -= fy;
                }
            }
            // 연결선 스프링 인력
            for (const e of edges) {
                const a = nodeMap[e.source], b = nodeMap[e.target];
                if (!a || !b) continue;
                let dx = b.x - a.x, dy = b.y - a.y;
                let dist = Math.sqrt(dx * dx + dy * dy) || 1;
                let targetDist = 140;
                let force = (dist - targetDist) * 0.012 * (0.5 + (e.weight || 0.5));
                let fx = (dx / dist) * force, fy = (dy / dist) * force;
                a.vx += fx; a.vy += fy;
                b.vx -= fx; b.vy -= fy;
            }
            for (const n of nodes) {
                if (n === draggingNode) continue;
                n.vx *= 0.85; n.vy *= 0.85;
                n.x = Math.max(40, Math.min(width - 40, n.x + n.vx));
                n.y = Math.max(40, Math.min(height - 40, n.y + n.vy));
            }
        }

        function draw() {
            ctx.clearRect(0, 0, width, height);
            const q = (filterInput.value || "").trim().toLowerCase().replace(/^#/, "");

            // 엣지 그리기
            for (const e of edges) {
                const a = nodeMap[e.source], b = nodeMap[e.target];
                if (!a || !b) continue;
                const isHighlighted = selectedId && (e.source === selectedId || e.target === selectedId);
                ctx.beginPath();
                ctx.moveTo(a.x, a.y);
                ctx.lineTo(b.x, b.y);
                ctx.strokeStyle = isHighlighted ? "rgba(88,166,255,0.85)" : "rgba(139,148,158,0.28)";
                ctx.lineWidth = isHighlighted ? 2.4 : Math.max(1, (e.weight || 0.4) * 2);
                ctx.stroke();
            }

            // 노드 그리기
            for (const n of nodes) {
                const hay = (n.label + " " + (n.tags || []).join(" ")).toLowerCase();
                const matched = !q || hay.includes(q);
                const isSel = n.id === selectedId;

                ctx.beginPath();
                ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
                ctx.fillStyle = isSel ? "#58a6ff" : (matched ? "#238636" : "rgba(48,54,61,0.5)");
                ctx.fill();
                ctx.lineWidth = isSel ? 3 : 1.5;
                ctx.strokeStyle = isSel ? "#f0f6fc" : "#8b949e";
                ctx.stroke();

                ctx.font = isSel ? "bold 12px Malgun Gothic" : "11px Malgun Gothic";
                ctx.fillStyle = matched ? "#e6edf3" : "rgba(139,148,158,0.4)";
                ctx.textAlign = "center";
                ctx.fillText(n.label.slice(0, 22), n.x, n.y + n.r + 14);
            }
        }

        function loop() {
            tick();
            draw();
            requestAnimationFrame(loop);
        }

        function hitTest(x, y) {
            for (let i = nodes.length - 1; i >= 0; i--) {
                const n = nodes[i];
                const dx = x - n.x, dy = y - n.y;
                if (dx * dx + dy * dy <= (n.r + 6) * (n.r + 6)) return n;
            }
            return null;
        }

        canvas.addEventListener("mousedown", (e) => {
            const rect = canvas.getBoundingClientRect();
            const hit = hitTest(e.clientX - rect.left, e.clientY - rect.top);
            if (hit) {
                draggingNode = hit;
                selectNode(hit.id);
            }
        });
        window.addEventListener("mousemove", (e) => {
            if (!draggingNode) return;
            const rect = canvas.getBoundingClientRect();
            draggingNode.x = e.clientX - rect.left;
            draggingNode.y = e.clientY - rect.top;
            draggingNode.vx = 0; draggingNode.vy = 0;
        });
        window.addEventListener("mouseup", () => { draggingNode = null; });
        reloadBtn.addEventListener("click", loadGraph);

        loadGraph();
        loop();
    </script>
</body>
</html>
"""
