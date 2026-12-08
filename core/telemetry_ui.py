"""
core/telemetry_ui.py
피루(Piru) LLM 토큰 사용량 · 예상 API 비용 · 응답 속도 · Failover 모니터링 대시보드 (/monitor)
- 외부 CDN 의존성 없이 순수 HTML/CSS/SVG/JS로 동작합니다.
- 일별 호출량·토큰·예상 비용·평균 지연 막대 차트, Tier 1→2→3 비중 바, 실시간 모델 서킷 브레이커 상태,
  모델별 상세 통계, Failover 타임라인 및 최근 호출 로그를 한 화면에서 시각화합니다.
"""

TELEMETRY_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>피루 LLM 모니터링 대시보드</title>
    <style>
        :root {
            --bg: #0d1117;
            --panel: #161b22;
            --card: #1c2128;
            --border: #30363d;
            --text: #e6edf3;
            --muted: #8b949e;
            --blue: #58a6ff;
            --green: #3fb950;
            --yellow: #d29922;
            --red: #f85149;
            --purple: #bc8cff;
            --cyan: #39c5cf;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Malgun Gothic', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }
        body { background: var(--bg); color: var(--text); min-height: 100vh; display: flex; flex-direction: column; }
        header {
            background: var(--panel); border-bottom: 1px solid var(--border); padding: 12px 20px;
            display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
            position: sticky; top: 0; z-index: 10;
        }
        header h1 { font-size: 1.05rem; color: var(--blue); display: flex; align-items: center; gap: 8px; }
        header .sub { font-size: 0.78rem; color: var(--muted); font-weight: 400; }
        .controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
        .seg { display: inline-flex; background: var(--bg); border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
        .seg button {
            background: transparent; color: var(--muted); border: none; padding: 6px 10px;
            font-size: 0.8rem; cursor: pointer;
        }
        .seg button.active { background: #1f6feb; color: #fff; font-weight: 600; }
        .btn {
            background: #21262d; color: var(--text); border: 1px solid var(--border); border-radius: 8px;
            padding: 6px 12px; font-size: 0.8rem; cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 5px;
        }
        .btn:hover { background: #30363d; }
        .btn.on { border-color: var(--green); color: var(--green); }

        main { max-width: 1360px; width: 100%; margin: 0 auto; padding: 18px 20px 40px; display: flex; flex-direction: column; gap: 16px; }

        .kpi-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; }
        @media (max-width: 1024px) { .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
        @media (max-width: 560px) { .kpi-grid { grid-template-columns: 1fr; } }
        .kpi {
            background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px;
            display: flex; flex-direction: column; gap: 6px;
        }
        .kpi .label { font-size: 0.78rem; color: var(--muted); display: flex; justify-content: space-between; align-items: center; }
        .kpi .val { font-size: 1.5rem; font-weight: 700; color: #fff; letter-spacing: -0.02em; }
        .kpi .sub { font-size: 0.76rem; color: var(--muted); }

        .panel {
            background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px;
            display: flex; flex-direction: column; gap: 12px;
        }
        .panel-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
        .panel-title { font-size: 0.95rem; font-weight: 700; color: #f0f6fc; display: flex; align-items: center; gap: 8px; }
        .muted { color: var(--muted); font-size: 0.78rem; }

        .two-col { display: grid; grid-template-columns: 1.35fr 1fr; gap: 16px; }
        @media (max-width: 960px) { .two-col { grid-template-columns: 1fr; } }

        /* Health chips */
        .health-grid { display: flex; flex-wrap: wrap; gap: 8px; }
        .health-chip {
            background: var(--card); border: 1px solid var(--border); border-radius: 9px; padding: 8px 11px;
            display: flex; align-items: center; gap: 8px; font-size: 0.8rem;
        }
        .dot { width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; }
        .dot.ok { background: var(--green); box-shadow: 0 0 6px rgba(63,185,80,0.6); }
        .dot.warn { background: var(--yellow); box-shadow: 0 0 6px rgba(210,153,34,0.6); }
        .dot.err { background: var(--red); box-shadow: 0 0 6px rgba(248,81,73,0.6); }
        .dot.off { background: #6e7681; }
        .rank-badge { font-size: 0.7rem; color: var(--muted); background: var(--bg); padding: 1px 6px; border-radius: 999px; border: 1px solid var(--border); }

        /* Tier bar */
        .tier-bar { height: 14px; border-radius: 999px; overflow: hidden; background: var(--bg); border: 1px solid var(--border); display: flex; }
        .tier-seg-1 { background: var(--blue); }
        .tier-seg-2 { background: var(--purple); }
        .tier-seg-3 { background: var(--green); }
        .tier-legend { display: flex; gap: 16px; flex-wrap: wrap; font-size: 0.8rem; }
        .tier-legend .item { display: flex; align-items: center; gap: 6px; }
        .swatch { width: 10px; height: 10px; border-radius: 3px; }

        /* Chart */
        .chart-wrap { width: 100%; height: 220px; position: relative; }
        .chart-bars {
            display: flex; align-items: flex-end; gap: 6px; height: 185px; padding: 12px 6px 0;
            border-bottom: 1px solid var(--border);
        }
        .bar-col { flex: 1; min-width: 14px; height: 100%; display: flex; flex-direction: column; justify-content: flex-end; align-items: center; position: relative; }
        .bar-fill {
            width: 100%; max-width: 34px; border-radius: 5px 5px 0 0; min-height: 2px;
            background: linear-gradient(180deg, #58a6ff 0%, #1f6feb 100%);
            transition: height 0.25s ease, filter 0.15s;
        }
        .bar-col:hover .bar-fill { filter: brightness(1.2); }
        .bar-val { font-size: 0.68rem; color: var(--muted); margin-bottom: 4px; white-space: nowrap; }
        .bar-date { font-size: 0.68rem; color: var(--muted); margin-top: 6px; white-space: nowrap; }
        .bar-fail-dot {
            position: absolute; top: 2px; width: 6px; height: 6px; border-radius: 50%; background: var(--red);
        }

        /* Tables */
        .table-wrap { overflow-x: auto; }
        table { width: 100%; border-collapse: collapse; font-size: 0.81rem; }
        th, td { padding: 8px 10px; border-bottom: 1px solid #21262d; text-align: left; white-space: nowrap; }
        th { color: var(--muted); font-weight: 600; font-size: 0.76rem; background: rgba(13,17,23,0.45); }
        tr:hover td { background: rgba(88,166,255,0.05); }
        .num { text-align: right; font-variant-numeric: tabular-nums; }
        .pill {
            display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.72rem; font-weight: 600;
        }
        .pill.t1 { background: rgba(88,166,255,0.16); color: #79c0ff; }
        .pill.t2 { background: rgba(188,140,255,0.16); color: #d2a8ff; }
        .pill.t3 { background: rgba(63,185,80,0.16); color: #7ee787; }
        .pill.ok { background: rgba(63,185,80,0.16); color: #7ee787; }
        .pill.err { background: rgba(248,81,73,0.18); color: #ffa198; }
        .pill.warn { background: rgba(210,153,34,0.2); color: #e3b341; }
        .wrap-cell { white-space: normal; max-width: 340px; word-break: break-word; color: var(--muted); }
        .empty { text-align: center; padding: 28px 12px; color: var(--muted); font-size: 0.84rem; }
        .note-box { font-size: 0.76rem; color: var(--muted); background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; }
    </style>
</head>
<body>
    <header>
        <div>
            <h1>📊 피루 LLM 모니터링 대시보드 <span class="sub" id="updated-at">불러오는 중...</span></h1>
        </div>
        <div class="controls">
            <div class="seg" id="days-seg">
                <button data-days="1">오늘</button>
                <button data-days="7">7일</button>
                <button data-days="14" class="active">14일</button>
                <button data-days="30">30일</button>
            </div>
            <button class="btn on" id="auto-btn" title="15초마다 자동 갱신">⏱️ 자동 갱신 ON</button>
            <button class="btn" id="refresh-btn">🔄 새로고침</button>
            <a class="btn" href="/">💬 채팅으로 돌아가기</a>
        </div>
    </header>

    <main>
        <!-- KPI Cards -->
        <section class="kpi-grid">
            <div class="kpi">
                <div class="label"><span>총 LLM 호출</span><span id="kpi-success-badge" class="pill ok">-</span></div>
                <div class="val" id="kpi-calls">-</div>
                <div class="sub" id="kpi-calls-sub">오늘 0건</div>
            </div>
            <div class="kpi">
                <div class="label"><span>총 토큰 사용량</span><span>Tokens</span></div>
                <div class="val" id="kpi-tokens">-</div>
                <div class="sub" id="kpi-tokens-sub">입력 0 · 출력 0</div>
            </div>
            <div class="kpi">
                <div class="label"><span>예상 API 비용</span><span>USD / KRW</span></div>
                <div class="val" id="kpi-cost">-</div>
                <div class="sub" id="kpi-cost-sub">오늘 ₩0</div>
            </div>
            <div class="kpi">
                <div class="label"><span>평균 응답 속도</span><span id="kpi-p95">P95 -</span></div>
                <div class="val" id="kpi-latency">-</div>
                <div class="sub">정상 응답 기준 지연 시간</div>
            </div>
            <div class="kpi">
                <div class="label"><span>Failover 전환</span><span>Tier / Model</span></div>
                <div class="val" id="kpi-failovers">-</div>
                <div class="sub" id="kpi-failovers-sub">오늘 0건</div>
            </div>
        </section>

        <!-- Live Circuit Breaker & Tier Status -->
        <section class="panel">
            <div class="panel-head">
                <div class="panel-title">🩺 실시간 모델 서킷 브레이커 & 3-Tier 백업 상태</div>
                <span class="muted" id="tier-summary-label">Tier 1 Gemini → Tier 2 예비 클라우드 → Tier 3 로컬 Ollama</span>
            </div>
            <div class="health-grid" id="health-grid"></div>
            <div class="tier-bar" id="tier-bar"></div>
            <div class="tier-legend" id="tier-legend"></div>
        </section>

        <!-- Daily Chart + Model Table -->
        <section class="two-col">
            <div class="panel">
                <div class="panel-head">
                    <div class="panel-title">📈 일별 추이</div>
                    <div class="seg" id="metric-seg">
                        <button data-metric="calls" class="active">호출 수</button>
                        <button data-metric="total_tokens">토큰</button>
                        <button data-metric="cost_usd">비용($)</button>
                        <button data-metric="avg_latency_ms">응답속도(ms)</button>
                    </div>
                </div>
                <div class="chart-wrap">
                    <div class="chart-bars" id="daily-chart"></div>
                </div>
                <div class="muted">빨간 점 표시 날짜는 Failover 이벤트가 발생한 날입니다.</div>
            </div>

            <div class="panel">
                <div class="panel-head">
                    <div class="panel-title">🧠 모델별 호출 · 토큰 · 비용</div>
                    <span class="muted" id="model-count">0개 모델</span>
                </div>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>Tier</th>
                                <th>모델</th>
                                <th class="num">호출</th>
                                <th class="num">성공률</th>
                                <th class="num">평균(ms)</th>
                                <th class="num">토큰</th>
                                <th class="num">비용(₩)</th>
                            </tr>
                        </thead>
                        <tbody id="model-tbody"></tbody>
                    </table>
                </div>
            </div>
        </section>

        <!-- Failover History -->
        <section class="panel">
            <div class="panel-head">
                <div class="panel-title">🔀 Tier 1 → 2 → 3 및 모델 Failover 전환 이력</div>
                <div class="muted" id="failover-switches">전환 요약 없음</div>
            </div>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>시각 (KST)</th>
                            <th>전환 경로</th>
                            <th>이전 모델 → 대체 모델</th>
                            <th>단계</th>
                            <th>결과</th>
                            <th>원인</th>
                        </tr>
                    </thead>
                    <tbody id="failover-tbody"></tbody>
                </table>
            </div>
        </section>

        <!-- Recent Calls -->
        <section class="panel">
            <div class="panel-head">
                <div class="panel-title">🧾 최근 LLM 호출 로그 (최대 30건)</div>
                <span class="muted">실시간 디버깅용</span>
            </div>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>시각 (KST)</th>
                            <th>Tier</th>
                            <th>모델</th>
                            <th>단계</th>
                            <th>상태</th>
                            <th class="num">지연(ms)</th>
                            <th class="num">입력/출력 토큰</th>
                            <th class="num">비용($)</th>
                            <th>비고</th>
                        </tr>
                    </thead>
                    <tbody id="recent-tbody"></tbody>
                </table>
            </div>
            <div class="note-box" id="pricing-note"></div>
        </section>
    </main>

    <script>
        // URL ?token= 우선, 없으면 모바일 PWA가 같은 주소에 저장해 둔 토큰 사용
        const fragmentToken = new URLSearchParams(window.location.hash.slice(1)).get("token");
        if (fragmentToken) history.replaceState(null, "", location.pathname + location.search);
        const urlToken = new URLSearchParams(window.location.search).get("token") || fragmentToken
            || localStorage.getItem("piru_access_token") || "";
        const authHeaders = urlToken ? { "Authorization": `Bearer ${urlToken}` } : {};

        let selectedDays = 14;
        let selectedMetric = "calls";
        let autoRefresh = true;
        let latestData = null;

        function esc(s) {
            return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
        }
        function fmtNum(n) { return Number(n || 0).toLocaleString("ko-KR"); }
        function fmtTime(iso) {
            if (!iso) return "-";
            return iso.replace("T", " ").replace(/\+09:00$/, "");
        }
        function tierBadge(tier) {
            if (tier === "tier1_gemini") return '<span class="pill t1">Tier 1 · Gemini</span>';
            if (tier === "tier2_cloud") return '<span class="pill t2">Tier 2 · Cloud</span>';
            if (tier === "tier3_ollama") return '<span class="pill t3">Tier 3 · Ollama</span>';
            return `<span class="pill">${esc(tier)}</span>`;
        }
        function fmtCompact(metric, val) {
            const v = Number(val || 0);
            if (v === 0) return "";
            if (metric === "cost_usd") return "$" + (v < 0.01 ? v.toFixed(4) : v.toFixed(2));
            if (metric === "avg_latency_ms") return v + "ms";
            if (v >= 1000000) return (v / 1000000).toFixed(1) + "M";
            if (v >= 1000) return (v / 1000).toFixed(1) + "k";
            return String(v);
        }

        function renderChart() {
            const wrap = document.getElementById("daily-chart");
            if (!latestData || !latestData.daily_series || !latestData.daily_series.length) {
                wrap.innerHTML = '<div class="empty" style="width:100%;">표시할 데이터가 없습니다.</div>';
                return;
            }
            const series = latestData.daily_series;
            const maxVal = Math.max(1, ...series.map(d => Number(d[selectedMetric] || 0)));
            wrap.innerHTML = series.map(d => {
                const v = Number(d[selectedMetric] || 0);
                const pct = v > 0 ? Math.max(4, Math.round((v / maxVal) * 100)) : 0;
                const labelDate = d.date.slice(5);
                const tip = `${d.date} | 호출 ${d.calls}건 | 토큰 ${fmtNum(d.total_tokens)} | 비용 $${Number(d.cost_usd).toFixed(4)} | 평균 ${d.avg_latency_ms}ms | Failover ${d.failovers}건`;
                return `
                    <div class="bar-col" title="${esc(tip)}">
                        ${d.failovers > 0 ? '<div class="bar-fail-dot"></div>' : ''}
                        <div class="bar-val">${esc(fmtCompact(selectedMetric, v))}</div>
                        <div class="bar-fill" style="height:${pct}%;"></div>
                        <div class="bar-date">${esc(labelDate)}</div>
                    </div>
                `;
            }).join("");
        }

        function renderAll(data) {
            latestData = data;
            const ov = data.overview || {};
            document.getElementById("updated-at").textContent = `기준: ${fmtTime(data.generated_at)} (최근 ${data.days}일)`;
            document.getElementById("kpi-calls").textContent = fmtNum(ov.total_calls);
            document.getElementById("kpi-calls-sub").textContent = `오늘 ${fmtNum(ov.today_calls)}건 · 실패 ${fmtNum(ov.error_calls)}건`;
            const sb = document.getElementById("kpi-success-badge");
            sb.textContent = `성공률 ${ov.success_rate}%`;
            sb.className = "pill " + (ov.success_rate >= 95 ? "ok" : (ov.success_rate >= 80 ? "warn" : "err"));

            document.getElementById("kpi-tokens").textContent = fmtNum(ov.total_tokens);
            document.getElementById("kpi-tokens-sub").textContent = `입력 ${fmtNum(ov.prompt_tokens)} · 출력 ${fmtNum(ov.completion_tokens)}`;

            if (data.billing_tier === "free") {
                document.getElementById("kpi-cost").textContent = "₩0 (무료 티어)";
                document.getElementById("kpi-cost-sub").textContent = `유료 환산 참고: $${Number(ov.cost_usd || 0).toFixed(4)} (약 ₩${fmtNum(Math.round(ov.cost_krw || 0))})`;
            } else {
                document.getElementById("kpi-cost").textContent = `$${Number(ov.cost_usd || 0).toFixed(4)}`;
                document.getElementById("kpi-cost-sub").textContent = `약 ₩${fmtNum(Math.round(ov.cost_krw || 0))} (오늘 ₩${fmtNum(Math.round(ov.today_cost_krw || 0))})`;
            }

            document.getElementById("kpi-latency").textContent = `${fmtNum(ov.avg_latency_ms)} ms`;
            document.getElementById("kpi-p95").textContent = `P95 ${fmtNum(ov.p95_latency_ms)}ms`;

            document.getElementById("kpi-failovers").textContent = `${fmtNum(ov.failover_count)}건`;
            document.getElementById("kpi-failovers-sub").textContent = `오늘 ${fmtNum(ov.today_failovers)}건`;

            // Live health chips
            const healthGrid = document.getElementById("health-grid");
            const lh = data.live_health || {};
            const chips = [];
            (lh.tier1_models || []).forEach(m => {
                const dotClass = m.healthy ? "ok" : (m.cooldown_remaining_sec > 3600 ? "err" : "warn");
                const note = m.healthy ? "HEALTHY" : `${m.status} (${m.cooldown_remaining_sec}s)`;
                chips.push(`
                    <div class="health-chip">
                        <span class="rank-badge">#${m.rank}</span>
                        <span class="dot ${dotClass}"></span>
                        <strong>${esc(m.model)}</strong>
                        <span class="muted">${esc(note)}</span>
                    </div>
                `);
            });
            chips.push(`
                <div class="health-chip">
                    <span class="rank-badge">T2</span>
                    <span class="dot ${lh.tier2_configured ? "ok" : "off"}"></span>
                    <strong>예비 클라우드</strong>
                    <span class="muted">${lh.tier2_configured ? esc(lh.tier2_model) : "미설정"}</span>
                </div>
            `);
            chips.push(`
                <div class="health-chip">
                    <span class="rank-badge">T3</span>
                    <span class="dot ${lh.tier3_ollama_enabled ? "ok" : "off"}"></span>
                    <strong>로컬 Ollama</strong>
                    <span class="muted">${lh.tier3_ollama_enabled ? esc(lh.tier3_model) : "비활성"}</span>
                </div>
            `);
            healthGrid.innerHTML = chips.join("");

            // Tier distribution bar
            const byTier = data.by_tier || [];
            const totalTCalls = byTier.reduce((a, b) => a + (b.calls || 0), 0);
            const barEl = document.getElementById("tier-bar");
            const legEl = document.getElementById("tier-legend");
            const segColors = { tier1_gemini: "tier-seg-1", tier2_cloud: "tier-seg-2", tier3_ollama: "tier-seg-3" };
            const swatchColors = { tier1_gemini: "#58a6ff", tier2_cloud: "#bc8cff", tier3_ollama: "#3fb950" };
            barEl.innerHTML = byTier.map(t => {
                const w = totalTCalls > 0 ? ((t.calls / totalTCalls) * 100) : 0;
                return `<div class="${segColors[t.tier] || 'tier-seg-1'}" style="width:${w.toFixed(1)}%;" title="${esc(t.label)}: ${t.calls}건"></div>`;
            }).join("");
            legEl.innerHTML = byTier.map(t => {
                const pct = totalTCalls > 0 ? ((t.calls / totalTCalls) * 100).toFixed(1) : "0.0";
                return `<div class="item"><span class="swatch" style="background:${swatchColors[t.tier] || '#58a6ff'};"></span><span>${esc(t.label)}: <strong>${fmtNum(t.calls)}건</strong> (${pct}%) · 토큰 ${fmtNum(t.tokens)}</span></div>`;
            }).join("");

            // Daily chart
            renderChart();

            // Model table
            const models = data.by_model || [];
            document.getElementById("model-count").textContent = `${models.length}개 모델`;
            const mBody = document.getElementById("model-tbody");
            if (!models.length) {
                mBody.innerHTML = '<tr><td colspan="7" class="empty">아직 기록된 LLM 호출이 없습니다. 피루와 대화를 시작하면 자동으로 집계됩니다.</td></tr>';
            } else {
                mBody.innerHTML = models.map(m => `
                    <tr>
                        <td>${tierBadge(m.tier)}</td>
                        <td><strong>${esc(m.model)}</strong></td>
                        <td class="num">${fmtNum(m.calls)}</td>
                        <td class="num">${m.success_rate}%</td>
                        <td class="num">${fmtNum(m.avg_latency_ms)}</td>
                        <td class="num">${fmtNum(m.total_tokens)}</td>
                        <td class="num">₩${fmtNum(Math.round(m.cost_krw || 0))}</td>
                    </tr>
                `).join("");
            }

            // Failovers table
            const sw = data.tier_switch_counts || {};
            const swEntries = Object.entries(sw);
            document.getElementById("failover-switches").textContent = swEntries.length
                ? swEntries.map(([k, v]) => `${k}: ${v}건`).join(" · ")
                : "기간 내 Failover 없음 (안정 가동 중)";

            const fBody = document.getElementById("failover-tbody");
            const failovers = data.recent_failovers || [];
            if (!failovers.length) {
                fBody.innerHTML = '<tr><td colspan="6" class="empty">기록된 Failover 전환 이력이 없습니다.</td></tr>';
            } else {
                fBody.innerHTML = failovers.map(f => `
                    <tr>
                        <td>${esc(fmtTime(f.ts))}</td>
                        <td>${tierBadge(f.from_tier)} → ${tierBadge(f.to_tier)}</td>
                        <td><code>${esc(f.from_model)}</code> → <code>${esc(f.to_model)}</code></td>
                        <td>${esc(f.stage)}</td>
                        <td>${f.resolved ? '<span class="pill ok">복구 성공</span>' : '<span class="pill err">전환 실패</span>'}</td>
                        <td class="wrap-cell">${esc(f.reason)}</td>
                    </tr>
                `).join("");
            }

            // Recent calls
            const rBody = document.getElementById("recent-tbody");
            const calls = data.recent_calls || [];
            if (!calls.length) {
                rBody.innerHTML = '<tr><td colspan="9" class="empty">최근 호출 기록이 없습니다.</td></tr>';
            } else {
                rBody.innerHTML = calls.map(c => {
                    const stPill = c.status === "ok"
                        ? '<span class="pill ok">OK</span>'
                        : (c.status === "timeout" ? '<span class="pill warn">TIMEOUT</span>' : `<span class="pill err">${esc(c.error_code || "ERR")}</span>`);
                    return `
                        <tr>
                            <td>${esc(fmtTime(c.ts))}</td>
                            <td>${tierBadge(c.tier)}</td>
                            <td><code>${esc(c.model)}</code></td>
                            <td>${esc(c.stage)}</td>
                            <td>${stPill}</td>
                            <td class="num">${fmtNum(c.latency_ms)}</td>
                            <td class="num">${fmtNum(c.prompt_tokens)} / ${fmtNum(c.completion_tokens)}</td>
                            <td class="num">$${Number(c.cost_usd || 0).toFixed(5)}</td>
                            <td class="wrap-cell">${esc(c.error_summary || "-")}</td>
                        </tr>
                    `;
                }).join("");
            }

            document.getElementById("pricing-note").textContent = "💡 " + (data.pricing_note || "");
        }

        async function loadData() {
            try {
                const res = await fetch(`/monitor/data?days=${selectedDays}`, { headers: authHeaders });
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                const data = await res.json();
                renderAll(data);
            } catch (err) {
                document.getElementById("updated-at").textContent = `로드 실패: ${err.message}`;
            }
        }

        document.querySelectorAll("#days-seg button").forEach(btn => {
            btn.addEventListener("click", () => {
                document.querySelectorAll("#days-seg button").forEach(b => b.classList.remove("active"));
                btn.classList.add("active");
                selectedDays = Number(btn.dataset.days || 14);
                loadData();
            });
        });

        document.querySelectorAll("#metric-seg button").forEach(btn => {
            btn.addEventListener("click", () => {
                document.querySelectorAll("#metric-seg button").forEach(b => b.classList.remove("active"));
                btn.classList.add("active");
                selectedMetric = btn.dataset.metric || "calls";
                renderChart();
            });
        });

        document.getElementById("refresh-btn").addEventListener("click", loadData);
        document.getElementById("auto-btn").addEventListener("click", (e) => {
            autoRefresh = !autoRefresh;
            e.currentTarget.classList.toggle("on", autoRefresh);
            e.currentTarget.textContent = autoRefresh ? "⏱️ 자동 갱신 ON" : "⏱️ 자동 갱신 OFF";
        });

        loadData();
        setInterval(() => { if (autoRefresh) loadData(); }, 15000);
    </script>
</body>
</html>
"""
