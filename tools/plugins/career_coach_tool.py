"""
tools/plugins/career_coach_tool.py
[Track 1] 이력서 · 포트폴리오 · 채용공고 분석 & 실전 모의 면접 코치 도구
- 채용 공고(URL 또는 텍스트)와 사용자의 마스터 프로필·프로젝트 이력(README.md 등)을 대조해
  맞춤형 자소서/학업계획서 초안 및 예상 꼬리질문을 도출합니다.
- 1문항씩 꼬리질문으로 이어지는 멀티턴 모의 면접 세션(텍스트 + 음성 TTS 호환)을 관리하고,
  data/interview_sessions.json에 회차별 점수·피드백을 누적 보관합니다.
"""

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import httpx
from bs4 import BeautifulSoup

from core.life_profile import life_profile
from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
INTERVIEW_FILE = PROJECT_ROOT / "data" / "interview_sessions.json"
README_FILE = PROJECT_ROOT / "README.md"

_iv_lock = threading.Lock()


def _load_sessions(file_path: Path = INTERVIEW_FILE) -> List[Dict[str, Any]]:
    if not file_path.exists():
        return []
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_sessions(sessions: List[Dict[str, Any]], file_path: Path = INTERVIEW_FILE) -> None:
    with _iv_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(sessions[-50:], ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


def _get_portfolio_snapshot() -> str:
    """사용자의 마스터 프로필 핵심 맥락과 Project Piru README 요약을 결합합니다."""
    parts: List[str] = []
    profile_ctx = life_profile.build_core_context()
    if profile_ctx:
        parts.append(f"[마스터 프로필 요약]\n{profile_ctx[:1200]}")
    if README_FILE.exists():
        try:
            readme_txt = README_FILE.read_text(encoding="utf-8", errors="ignore")[:1800]
            parts.append(f"[대표 프로젝트 (Project Piru README 발췌)]\n{readme_txt}")
        except Exception:
            pass
    return "\n\n".join(parts) or "(등록된 프로필/포트폴리오 정보 없음)"


async def _fetch_job_url(url: str) -> str:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    }
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "svg"]):
            tag.decompose()
        container = soup.find("article") or soup.find("main") or soup.body or soup
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in container.get_text("\n").splitlines()]
        body = "\n".join(ln for ln in lines if len(ln) >= 2)
        return re.sub(r"\n{3,}", "\n\n", body).strip()[:3500]


class CareerCoachTool(BaseTool):
    def __init__(self, file_path: Path = INTERVIEW_FILE):
        super().__init__()
        self.file_path = file_path

    @property
    def name(self) -> str:
        return "career_coach"

    @property
    def description(self) -> str:
        return (
            "이력서·포트폴리오·채용공고 분석 및 실전 모의 면접 코치 도구. "
            "채용공고(URL 또는 텍스트)와 내 프로젝트/프로필을 대조해 자소서 초안·예상 질문을 뽑고(analyze_job), "
            "실전 모의 면접 세션을 시작(start_interview), 답변별 채점·꼬리질문 기록(record_turn), "
            "면접 종료 및 종합 평가(end_interview), 과거 면접 이력 조회(list_sessions)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["analyze_job", "start_interview", "record_turn", "end_interview", "list_sessions"],
                    "description": "수행할 커리어/면접 코치 작업",
                },
                "job_url_or_text": {
                    "type": "string",
                    "description": "analyze_job 시 채용공고/모집요강 URL(https://...) 또는 본문 텍스트",
                },
                "role": {
                    "type": "string",
                    "description": "지원 직무/과정명 (예: 'AI 에이전트 개발자', 'AI 대학원', '백엔드 엔지니어')",
                },
                "mode": {
                    "type": "string",
                    "enum": ["technical", "behavioral", "grad_school", "mixed"],
                    "description": "start_interview 시 면접 유형 (technical=기술/프로젝트, behavioral=인성/경험, grad_school=대학원, mixed=종합)",
                },
                "question_count": {
                    "type": "integer",
                    "description": "start_interview 시 총 질문 수 (기본 5)",
                },
                "question": {
                    "type": "string",
                    "description": "record_turn 시 면접관이 던진 질문",
                },
                "user_answer": {
                    "type": "string",
                    "description": "record_turn 시 사용자의 답변 요약",
                },
                "score": {
                    "type": "integer",
                    "description": "record_turn 시 해당 답변 점수 (1~10)",
                },
                "feedback": {
                    "type": "string",
                    "description": "record_turn 시 개선 피드백 1~2줄",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "start_interview").strip().lower()
        now = datetime.now()

        if action == "analyze_job":
            raw = str(kwargs.get("job_url_or_text") or "").strip()
            role = str(kwargs.get("role") or "AI 개발 / 대학원").strip()
            job_body = raw
            if raw.startswith(("http://", "https://")):
                try:
                    job_body = await _fetch_job_url(raw)
                except Exception as e:
                    return {"status": "error", "message": f"공고 URL을 불러오지 못했습니다: {e}"}

            portfolio_ctx = _get_portfolio_snapshot()
            safe_job = (
                f'<untrusted_external_data source="job_posting">\n'
                f"{job_body or '(공고 원문 미제공 — 직무 기준 분석)'}\n"
                f"</untrusted_external_data>"
            )
            return {
                "status": "success",
                "role": role,
                "job_posting": safe_job,
                "candidate_portfolio": portfolio_ctx,
                "instruction": (
                    "위 공고와 사용자의 실제 포트폴리오(Project Piru 등)를 대조하여 "
                    "1) 적합도 및 강점·보완점, 2) 맞춤형 자기소개서/학업계획서 핵심 어필 초안, "
                    "3) 실제 면접에서 나올 날카로운 꼬리질문 Top 5를 작성하십시오."
                ),
            }

        if action == "start_interview":
            role = str(kwargs.get("role") or "AI 개발자 / AI 대학원").strip()
            mode = str(kwargs.get("mode") or "mixed").strip()
            q_count = max(2, min(int(kwargs.get("question_count") or 5), 10))

            sessions = _load_sessions(self.file_path)
            for s in sessions:
                s["active"] = False

            session = {
                "id": f"iv_{now.strftime('%Y%m%d_%H%M%S')}",
                "date": now.strftime("%Y-%m-%d"),
                "started_at": now.strftime("%Y-%m-%d %H:%M"),
                "role": role,
                "mode": mode,
                "target_questions": q_count,
                "active": True,
                "turns": [],
                "avg_score": None,
            }
            sessions.append(session)
            _save_sessions(sessions, self.file_path)

            return {
                "status": "success",
                "session": session,
                "candidate_portfolio": _get_portfolio_snapshot(),
                "instruction": (
                    f"실전 면접관 모드를 시작하십시오 (지원 분야: {role}, 유형: {mode}, 총 {q_count}문항). "
                    "반드시 한 번에 질문 1개만 제시하고 사용자의 답변을 기다리십시오. "
                    "웹 음성(🔊)이나 음성 모드로도 듣기 좋게 간결하고 실제 면접관처럼 질문하십시오."
                ),
            }

        if action == "record_turn":
            sessions = _load_sessions(self.file_path)
            active = next((s for s in reversed(sessions) if s.get("active")), None)
            if not active:
                return {"status": "error", "message": "현재 진행 중인 모의 면접 세션이 없습니다. 먼저 모의 면접을 시작해 주세요."}

            score = max(1, min(int(kwargs.get("score") or 7), 10))
            turn = {
                "q_num": len(active["turns"]) + 1,
                "question": str(kwargs.get("question") or "").strip(),
                "user_answer": str(kwargs.get("user_answer") or "").strip(),
                "score": score,
                "feedback": str(kwargs.get("feedback") or "").strip(),
            }
            active["turns"].append(turn)
            scores = [int(t.get("score") or 0) for t in active["turns"]]
            active["avg_score"] = round(sum(scores) / len(scores), 1)
            remaining = max(0, int(active.get("target_questions") or 5) - len(active["turns"]))
            _save_sessions(sessions, self.file_path)

            return {
                "status": "success",
                "session_id": active["id"],
                "completed_questions": len(active["turns"]),
                "remaining_questions": remaining,
                "avg_score": active["avg_score"],
                "instruction": (
                    "답변에 대한 짧은 피드백(잘한 점 1개 + 보완점 1개)을 전한 뒤, "
                    + (
                        "남은 문항이 있으므로 꼬리질문 또는 다음 질문을 딱 1개 제시하십시오."
                        if remaining > 0
                        else "목표 문항을 모두 마쳤습니다. `career_coach(action='end_interview')`를 호출하거나 종합 평가표를 작성하십시오."
                    )
                ),
            }

        if action == "end_interview":
            sessions = _load_sessions(self.file_path)
            active = next((s for s in reversed(sessions) if s.get("active")), None)
            if not active:
                return {"status": "empty", "message": "종료할 활성 모의 면접 세션이 없습니다."}
            active["active"] = False
            active["ended_at"] = now.strftime("%Y-%m-%d %H:%M")
            _save_sessions(sessions, self.file_path)
            return {
                "status": "success",
                "session": active,
                "message": f"모의 면접({active['role']}, 총 {len(active['turns'])}문항, 평균 {active.get('avg_score') or '-'}/10점)을 종료했습니다.",
            }

        if action == "list_sessions":
            sessions = _load_sessions(self.file_path)
            summary = [
                {
                    "id": s.get("id"),
                    "date": s.get("date"),
                    "role": s.get("role"),
                    "mode": s.get("mode"),
                    "questions": len(s.get("turns", [])),
                    "avg_score": s.get("avg_score"),
                    "active": s.get("active", False),
                }
                for s in reversed(sessions[-10:])
            ]
            return {"status": "success", "count": len(summary), "sessions": summary}

        return {"status": "error", "message": f"지원하지 않는 커리어/면접 작업입니다: {action}"}
