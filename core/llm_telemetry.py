"""
core/llm_telemetry.py
피루(Piru) LLM 토큰 사용량 · API 예상 비용 · 응답 속도 · Failover 이력 추적 엔진
- SQLite(WAL) 기반 경량 영구 저장 (`data/llm_telemetry.db`)
- Tier 1(Gemini) / Tier 2(예비 클라우드) / Tier 3(로컬 Ollama) 호출 및 전환 이력 기록
- 외부 패키지 의존성 없음 (표준 라이브러리 sqlite3 + threading만 사용)
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

KST = timezone(timedelta(hours=9))
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "llm_telemetry.db"
USD_TO_KRW = 1400.0

# 모델별 예상 단가 (USD / 1M tokens: (input_per_1m, output_per_1m))
# 무료 티어(Gemini Free Tier) 사용 시 실제 청구는 $0일 수 있으며, 표준 API 공시가 기준 추정치입니다.
MODEL_PRICING_PER_1M: List[Tuple[str, Tuple[float, float]]] = [
    ("gemini-3.1-flash-lite", (0.075, 0.30)),
    ("gemini-3.5-flash-lite", (0.075, 0.30)),
    ("gemini-flash-lite", (0.075, 0.30)),
    ("gemini-2.0-flash-lite", (0.075, 0.30)),
    ("gemini-2.5-flash-lite", (0.10, 0.40)),
    ("gemini-3.8-flash", (0.15, 0.60)),
    ("gemini-3.5-flash", (0.15, 0.60)),
    ("gemini-2.5-flash", (0.15, 0.60)),
    ("gemini-2.0-flash", (0.10, 0.40)),
    ("gemini-flash", (0.15, 0.60)),
    ("gemini-2.5-pro", (1.25, 10.00)),
    ("gemini-pro", (1.25, 5.00)),
    ("gpt-4o-mini", (0.15, 0.60)),
    ("gpt-4o", (2.50, 10.00)),
    ("gpt-4.1-mini", (0.40, 1.60)),
    ("gpt-4.1", (2.00, 8.00)),
    ("claude-3-5-haiku", (0.80, 4.00)),
    ("claude-3-5-sonnet", (3.00, 15.00)),
    ("claude-sonnet", (3.00, 15.00)),
    ("llama-3.3-70b", (0.59, 0.79)),
    ("llama-3.1-8b", (0.05, 0.08)),
    ("deepseek-chat", (0.27, 1.10)),
]


def _now_kst() -> datetime:
    return datetime.now(KST)


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    tier: str = "tier1_gemini",
) -> float:
    """모델과 입출력 토큰 수를 기반으로 예상 API 비용(USD)을 계산합니다."""
    if tier == "tier3_ollama":
        return 0.0
    m_lower = (model or "").lower()
    if any(tag in m_lower for tag in ("ollama", "local", ":latest", ":8b", ":3b", ":7b")):
        return 0.0

    in_rate, out_rate = (0.15, 0.60)  # 보수적 Flash급 기본 단가
    for prefix, rates in MODEL_PRICING_PER_1M:
        if prefix in m_lower:
            in_rate, out_rate = rates
            break

    cost = (max(0, prompt_tokens) * in_rate + max(0, completion_tokens) * out_rate) / 1_000_000.0
    return round(cost, 8)


def extract_gemini_usage(response: Any) -> Tuple[int, int, int]:
    """google-genai GenerateContentResponse에서 (prompt, completion, total) 토큰을 추출합니다."""
    if response is None:
        return (0, 0, 0)
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return (0, 0, 0)
    prompt_t = int(getattr(meta, "prompt_token_count", 0) or 0)
    cand_t = int(getattr(meta, "candidates_token_count", 0) or 0)
    total_t = int(getattr(meta, "total_token_count", 0) or (prompt_t + cand_t))
    return (prompt_t, cand_t, total_t)


def extract_openai_usage(data: Any) -> Tuple[int, int, int]:
    """OpenAI 호환 /chat/completions JSON 응답에서 (prompt, completion, total) 토큰을 추출합니다."""
    if not isinstance(data, dict):
        return (0, 0, 0)
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return (0, 0, 0)
    prompt_t = int(usage.get("prompt_tokens") or 0)
    comp_t = int(usage.get("completion_tokens") or 0)
    total_t = int(usage.get("total_tokens") or (prompt_t + comp_t))
    return (prompt_t, comp_t, total_t)


def extract_usage(response: Any) -> Tuple[int, int, int]:
    """응답 형태를 자동 판별해 (prompt, completion, total) 토큰을 추출합니다.
    dict → OpenAI 호환 JSON, 그 외 → google-genai 응답 객체"""
    if isinstance(response, dict):
        return extract_openai_usage(response)
    return extract_gemini_usage(response)


def classify_error_code(error_msg: str) -> str:
    """오류 문자열을 대시보드 집계용 짧은 코드로 분류합니다."""
    msg = (error_msg or "").lower()
    if "timeout" in msg or "timed out" in msg:
        return "TIMEOUT"
    if "429" in msg or "resource_exhausted" in msg or "quota" in msg:
        return "429_QUOTA"
    if "503" in msg or "unavailable" in msg or "overload" in msg:
        return "503_OVERLOAD"
    if "404" in msg or "not_found" in msg:
        return "404_NOT_FOUND"
    if "401" in msg or "403" in msg or "api_key" in msg or "unauthorized" in msg:
        return "AUTH_ERROR"
    if "connect" in msg or "network" in msg or "dns" in msg:
        return "NETWORK"
    return "ERROR"


class LLMTelemetryStore:
    """LLM 호출 메트릭 및 Failover 이력을 SQLite에 안전하게 저장·집계하는 매니저"""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS llm_calls (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT NOT NULL,
                        date_kst TEXT NOT NULL,
                        tier TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        model TEXT NOT NULL,
                        stage TEXT NOT NULL,
                        status TEXT NOT NULL,
                        latency_ms INTEGER NOT NULL DEFAULT 0,
                        prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        completion_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                        error_code TEXT DEFAULT '',
                        error_summary TEXT DEFAULT ''
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS failover_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT NOT NULL,
                        date_kst TEXT NOT NULL,
                        from_tier TEXT NOT NULL,
                        to_tier TEXT NOT NULL,
                        from_model TEXT NOT NULL,
                        to_model TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        stage TEXT NOT NULL DEFAULT 'chat',
                        resolved INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_calls_date ON llm_calls(date_kst);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_calls_model ON llm_calls(model);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_failover_date ON failover_events(date_kst);")
                conn.commit()

    def record_call(
        self,
        *,
        tier: str,
        provider: str,
        model: str,
        stage: str = "chat",
        status: str = "ok",
        latency_ms: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        error_msg: str = "",
        timestamp: Optional[datetime] = None,
    ) -> None:
        """단일 LLM API 호출 결과를 기록합니다. 예외가 발생해도 호출부 흐름을 방해하지 않습니다."""
        try:
            now = timestamp.astimezone(KST) if timestamp else _now_kst()
            ts_str = now.isoformat(timespec="seconds")
            date_str = now.strftime("%Y-%m-%d")
            p_tok = max(0, int(prompt_tokens or 0))
            c_tok = max(0, int(completion_tokens or 0))
            t_tok = max(0, int(total_tokens or (p_tok + c_tok)))
            cost = estimate_cost_usd(model, p_tok, c_tok, tier=tier) if status == "ok" else 0.0
            err_code = classify_error_code(error_msg) if status != "ok" and error_msg else ""
            err_short = (error_msg or "")[:180]

            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO llm_calls (
                            ts, date_kst, tier, provider, model, stage, status,
                            latency_ms, prompt_tokens, completion_tokens, total_tokens,
                            estimated_cost_usd, error_code, error_summary
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ts_str,
                            date_str,
                            tier,
                            provider,
                            model or "unknown",
                            stage,
                            status,
                            max(0, int(latency_ms or 0)),
                            p_tok,
                            c_tok,
                            t_tok,
                            cost,
                            err_code,
                            err_short,
                        ),
                    )
                    conn.commit()
        except Exception:
            pass

    def record_failover(
        self,
        *,
        from_tier: str,
        to_tier: str,
        from_model: str,
        to_model: str,
        reason: str,
        stage: str = "chat",
        resolved: bool = True,
        timestamp: Optional[datetime] = None,
    ) -> None:
        """모델 폴백 또는 Tier 1→2→3 전환 이벤트를 기록합니다."""
        try:
            now = timestamp.astimezone(KST) if timestamp else _now_kst()
            ts_str = now.isoformat(timespec="seconds")
            date_str = now.strftime("%Y-%m-%d")
            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO failover_events (
                            ts, date_kst, from_tier, to_tier, from_model, to_model,
                            reason, stage, resolved
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ts_str,
                            date_str,
                            from_tier,
                            to_tier,
                            from_model or "-",
                            to_model or "-",
                            (reason or "")[:180],
                            stage,
                            1 if resolved else 0,
                        ),
                    )
                    conn.commit()
        except Exception:
            pass

    def get_incidents_since(self, since: datetime) -> Tuple[int, int, Dict[str, Any]]:
        """복귀 브리핑에 필요한 오류·전환 건수와 마지막 전환을 조회합니다."""
        start = since.astimezone(KST).isoformat(timespec="seconds")
        with self._lock:
            with self._connect() as conn:
                errors = conn.execute(
                    "SELECT COUNT(*) FROM llm_calls WHERE ts >= ? AND status != 'ok'", (start,),
                ).fetchone()[0]
                switches = conn.execute(
                    "SELECT COUNT(*) FROM failover_events WHERE ts >= ?", (start,),
                ).fetchone()[0]
                latest = conn.execute(
                    "SELECT from_model, to_model FROM failover_events WHERE ts >= ? ORDER BY ts DESC, id DESC LIMIT 1",
                    (start,),
                ).fetchone()
        return errors, switches, dict(latest) if latest else {}

    def get_dashboard_summary(self, days: int = 14) -> Dict[str, Any]:
        """지정 기간(최근 N일)의 토큰·비용·속도·Failover 통계를 집계해 반환합니다."""
        days = max(1, min(90, int(days or 14)))
        now = _now_kst()
        today_str = now.strftime("%Y-%m-%d")
        start_dt = now - timedelta(days=days - 1)
        start_date = start_dt.strftime("%Y-%m-%d")

        # 날짜 슬롯 초기화 (빈 날짜도 차트에 0으로 표시)
        date_slots: Dict[str, Dict[str, Any]] = {}
        for i in range(days):
            d = (start_dt + timedelta(days=i)).strftime("%Y-%m-%d")
            date_slots[d] = {
                "date": d,
                "calls": 0,
                "ok_calls": 0,
                "error_calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "avg_latency_ms": 0,
                "failovers": 0,
                "tier1_calls": 0,
                "tier2_calls": 0,
                "tier3_calls": 0,
            }

        with self._lock:
            with self._connect() as conn:
                # 1. 전체 기간 호출 집계
                rows = conn.execute(
                    """
                    SELECT * FROM llm_calls
                    WHERE date_kst >= ?
                    ORDER BY id DESC
                    """,
                    (start_date,),
                ).fetchall()

                failover_rows = conn.execute(
                    """
                    SELECT * FROM failover_events
                    WHERE date_kst >= ?
                    ORDER BY id DESC
                    """,
                    (start_date,),
                ).fetchall()

        total_calls = len(rows)
        ok_calls = 0
        error_calls = 0
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        total_cost_usd = 0.0
        ok_latencies: List[int] = []

        today_calls = 0
        today_tokens = 0
        today_cost_usd = 0.0
        today_failovers = 0

        daily_lat_acc: Dict[str, List[int]] = {d: [] for d in date_slots}
        model_acc: Dict[Tuple[str, str], Dict[str, Any]] = {}
        tier_acc: Dict[str, Dict[str, Any]] = {
            "tier1_gemini": {"tier": "tier1_gemini", "label": "Tier 1 · Gemini", "calls": 0, "ok_calls": 0, "tokens": 0, "cost_usd": 0.0},
            "tier2_cloud": {"tier": "tier2_cloud", "label": "Tier 2 · 예비 클라우드", "calls": 0, "ok_calls": 0, "tokens": 0, "cost_usd": 0.0},
            "tier3_ollama": {"tier": "tier3_ollama", "label": "Tier 3 · 로컬 Ollama", "calls": 0, "ok_calls": 0, "tokens": 0, "cost_usd": 0.0},
        }

        for r in rows:
            d = r["date_kst"]
            tier = r["tier"]
            model = r["model"]
            is_ok = r["status"] == "ok"
            lat = int(r["latency_ms"] or 0)
            p_t = int(r["prompt_tokens"] or 0)
            c_t = int(r["completion_tokens"] or 0)
            t_t = int(r["total_tokens"] or 0)
            cost = float(r["estimated_cost_usd"] or 0.0)

            if is_ok:
                ok_calls += 1
                if lat > 0:
                    ok_latencies.append(lat)
            else:
                error_calls += 1

            prompt_tokens += p_t
            completion_tokens += c_t
            total_tokens += t_t
            total_cost_usd += cost

            if d == today_str:
                today_calls += 1
                today_tokens += t_t
                today_cost_usd += cost

            if d in date_slots:
                slot = date_slots[d]
                slot["calls"] += 1
                if is_ok:
                    slot["ok_calls"] += 1
                    if lat > 0:
                        daily_lat_acc[d].append(lat)
                else:
                    slot["error_calls"] += 1
                slot["prompt_tokens"] += p_t
                slot["completion_tokens"] += c_t
                slot["total_tokens"] += t_t
                slot["cost_usd"] = round(slot["cost_usd"] + cost, 6)
                if tier == "tier1_gemini":
                    slot["tier1_calls"] += 1
                elif tier == "tier2_cloud":
                    slot["tier2_calls"] += 1
                elif tier == "tier3_ollama":
                    slot["tier3_calls"] += 1

            if tier not in tier_acc:
                tier_acc[tier] = {"tier": tier, "label": tier, "calls": 0, "ok_calls": 0, "tokens": 0, "cost_usd": 0.0}
            tier_acc[tier]["calls"] += 1
            if is_ok:
                tier_acc[tier]["ok_calls"] += 1
            tier_acc[tier]["tokens"] += t_t
            tier_acc[tier]["cost_usd"] = round(tier_acc[tier]["cost_usd"] + cost, 6)

            m_key = (tier, model)
            if m_key not in model_acc:
                model_acc[m_key] = {
                    "tier": tier,
                    "provider": r["provider"],
                    "model": model,
                    "calls": 0,
                    "ok_calls": 0,
                    "error_calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "_latencies": [],
                }
            m_entry = model_acc[m_key]
            m_entry["calls"] += 1
            if is_ok:
                m_entry["ok_calls"] += 1
                if lat > 0:
                    m_entry["_latencies"].append(lat)
            else:
                m_entry["error_calls"] += 1
            m_entry["prompt_tokens"] += p_t
            m_entry["completion_tokens"] += c_t
            m_entry["total_tokens"] += t_t
            m_entry["cost_usd"] = round(m_entry["cost_usd"] + cost, 6)

        for f in failover_rows:
            d = f["date_kst"]
            if d in date_slots:
                date_slots[d]["failovers"] += 1
            if d == today_str:
                today_failovers += 1

        for d, lats in daily_lat_acc.items():
            if lats:
                date_slots[d]["avg_latency_ms"] = int(round(sum(lats) / len(lats)))

        # 모델별 테이블 정리
        by_model: List[Dict[str, Any]] = []
        for entry in model_acc.values():
            lats = entry.pop("_latencies")
            entry["avg_latency_ms"] = int(round(sum(lats) / len(lats))) if lats else 0
            entry["success_rate"] = round((entry["ok_calls"] / entry["calls"]) * 100.0, 1) if entry["calls"] else 0.0
            entry["cost_krw"] = round(entry["cost_usd"] * USD_TO_KRW, 1)
            by_model.append(entry)
        by_model.sort(key=lambda x: (-x["calls"], x["model"]))

        # 지연 시간 평균 / P95 계산
        ok_latencies.sort()
        avg_latency_ms = int(round(sum(ok_latencies) / len(ok_latencies))) if ok_latencies else 0
        p95_latency_ms = 0
        if ok_latencies:
            idx = min(len(ok_latencies) - 1, int(len(ok_latencies) * 0.95))
            p95_latency_ms = ok_latencies[idx]

        # 최근 Failover & 최근 호출 목록
        recent_failovers = [
            {
                "id": f["id"],
                "ts": f["ts"],
                "from_tier": f["from_tier"],
                "to_tier": f["to_tier"],
                "from_model": f["from_model"],
                "to_model": f["to_model"],
                "reason": f["reason"],
                "stage": f["stage"],
                "resolved": bool(f["resolved"]),
            }
            for f in failover_rows[:50]
        ]

        recent_calls = [
            {
                "id": r["id"],
                "ts": r["ts"],
                "tier": r["tier"],
                "provider": r["provider"],
                "model": r["model"],
                "stage": r["stage"],
                "status": r["status"],
                "latency_ms": int(r["latency_ms"] or 0),
                "prompt_tokens": int(r["prompt_tokens"] or 0),
                "completion_tokens": int(r["completion_tokens"] or 0),
                "total_tokens": int(r["total_tokens"] or 0),
                "cost_usd": round(float(r["estimated_cost_usd"] or 0.0), 6),
                "error_code": r["error_code"] or "",
                "error_summary": r["error_summary"] or "",
            }
            for r in rows[:30]
        ]

        tier_switch_counts: Dict[str, int] = {}
        for f in failover_rows:
            k = f"{f['from_tier']} -> {f['to_tier']}"
            tier_switch_counts[k] = tier_switch_counts.get(k, 0) + 1

        return {
            "generated_at": now.isoformat(timespec="seconds"),
            "days": days,
            "usd_to_krw": USD_TO_KRW,
            "overview": {
                "total_calls": total_calls,
                "ok_calls": ok_calls,
                "error_calls": error_calls,
                "success_rate": round((ok_calls / total_calls) * 100.0, 1) if total_calls else 100.0,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "cost_usd": round(total_cost_usd, 6),
                "cost_krw": round(total_cost_usd * USD_TO_KRW, 1),
                "avg_latency_ms": avg_latency_ms,
                "p95_latency_ms": p95_latency_ms,
                "failover_count": len(failover_rows),
                "today_calls": today_calls,
                "today_tokens": today_tokens,
                "today_cost_usd": round(today_cost_usd, 6),
                "today_cost_krw": round(today_cost_usd * USD_TO_KRW, 1),
                "today_failovers": today_failovers,
            },
            "by_tier": list(tier_acc.values()),
            "tier_switch_counts": tier_switch_counts,
            "daily_series": list(date_slots.values()),
            "by_model": by_model,
            "recent_failovers": recent_failovers,
            "recent_calls": recent_calls,
            "pricing_note": "예상 비용은 표준 API 공시가(USD/1M 토큰, 환율 ₩1,400 기준) 추정치입니다. Gemini 무료 티어/로컬 Ollama 호출은 실제 과금과 다를 수 있습니다.",
        }


# 중앙 싱글톤 인스턴스
llm_telemetry = LLMTelemetryStore()


TIER_PROVIDERS: Dict[str, str] = {
    "tier1_gemini": "google_gemini",
    "tier2_cloud": "secondary_cloud",
    "tier3_ollama": "ollama",
}


def _is_timeout(error: BaseException, msg: str) -> bool:
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)) or "timeout" in type(error).__name__.lower():
        return True
    low = msg.lower()
    return "timeout" in low or "timed out" in low


class CallMeter:
    """LLM 호출 1건의 소요 시간을 재고 결과를 한 줄로 기록합니다.

        meter = CallMeter("tier1_gemini", model, "chat_s1")   # 생성 시점부터 시간 측정
        resp = await ...
        meter.ok(resp)                                       # 토큰 사용량은 응답에서 자동 추출
        ...
        except Exception as e:
            meter.fail(e, "Timeout 8.0s")                    # 타임아웃/오류 상태 자동 판별
    """

    def __init__(self, tier: str, model: str, stage: str, provider: Optional[str] = None):
        self.tier = tier
        self.model = model
        self.stage = stage
        self.provider = provider or TIER_PROVIDERS.get(tier, tier)
        self._t0 = time.perf_counter()

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._t0) * 1000)

    def ok(self, response: Any = None, *, success: bool = True) -> None:
        """성공 기록. success=False면 응답은 왔지만 본문이 비어 있던 경우로 'error' 기록 (토큰은 그대로 집계)"""
        p_tok, c_tok, t_tok = extract_usage(response)
        llm_telemetry.record_call(
            tier=self.tier, provider=self.provider, model=self.model, stage=self.stage,
            status="ok" if success else "error", latency_ms=self.elapsed_ms,
            prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=t_tok,
            error_msg="" if success else "빈 응답",
        )

    def fail(self, error: BaseException, default_msg: str = "") -> None:
        """실패 기록. 메시지가 비어 있는 예외(TimeoutError 등)는 default_msg → 예외 이름 순으로 대체"""
        msg = str(error) or default_msg or type(error).__name__
        llm_telemetry.record_call(
            tier=self.tier, provider=self.provider, model=self.model, stage=self.stage,
            status="timeout" if _is_timeout(error, msg) else "error",
            latency_ms=self.elapsed_ms, error_msg=msg,
        )
