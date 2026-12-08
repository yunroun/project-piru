"""
core/subagents/workers.py
[Track 3] 온디맨드 전문 워커 구현체
1. DeepResearchWorker: 다중 웹 검색·본문 수집·비교 보고서 작성 후 소멸
2. StudyCoachWorker: 자격증/전공 오답 분석, 학업계획서·코드 심층 첨삭 후 소멸
"""

import asyncio
import re
import subprocess
from pathlib import Path
from typing import List, Tuple

from core.subagents.base import BaseSubAgent, LLMCaller
from core.subagents.repair_draft import RepairDraftWorker
from core.config import settings
from core.life_profile import life_profile
from tools.registry import registry

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REVIEW_ALLOWED_EXTS = {".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css", ".sql", ".sh", ".bat"}
REVIEW_BLOCKED_NAMES = {".env", "credentials.json", "token.json", "email_accounts.json"}
REVIEW_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", "data"}


class DeepResearchWorker(BaseSubAgent):
    name = "DeepResearchWorker"
    description = "다중 웹페이지 검색·비교 분석 후 핵심 요약 리포트만 반환하고 종료되는 심층 리서치 워커"

    async def _fetch_search(self, query: str) -> str:
        tool_name = "browser_agent" if "browser_agent" in registry.tools else "web_search"
        if tool_name not in registry.tools:
            return f"(검색 도구 없음: {query})"
        args = (
            {"action": "search_and_read", "target": query}
            if tool_name == "browser_agent"
            else {"query": query}
        )
        try:
            # 백그라운드 서브에이전트 → 아바타는 완료 시점에만 반응 (subagent.completed)
            res = await asyncio.wait_for(registry.execute_tool(tool_name, args, quiet=True), timeout=15.0)
            return str(res)[:2000]
        except Exception as e:
            return f"(검색 실패: {query} -> {e})"

    async def run(self, task: str, llm_call: LLMCaller) -> str:
        # 1) 검색 쿼리 2종 도출 (원문 핵심 + 비교/최신 관점)
        queries: List[str] = [task.strip()]
        if "비교" not in task and "최신" not in task:
            queries.append(f"{task.strip()} 최신 정리 비교")

        # 2) 병렬 웹 자료 수집 (메인 대화 컨텍스트와 완전 격리)
        raw_docs = await asyncio.gather(*(self._fetch_search(q) for q in queries))
        combined_evidence = "\n\n---\n\n".join(
            f"[검색어 {idx + 1}: {q}]\n{doc}" for idx, (q, doc) in enumerate(zip(queries, raw_docs))
        )

        # 3) 독립 워커 프롬프트로 핵심 리포트 합성
        system_prompt = (
            "당신은 피루(Piru) 산하의 일회용 심층 리서치 워커(DeepResearchWorker)입니다.\n"
            f"수집된 방대한 웹 원문에서 노이즈를 제거하고, {settings.USER_CALL_NAME}이 즉시 의사결정할 수 있도록 "
            "1) 핵심 요약(3줄), 2) 항목별 비교/근거, 3) 실행 추천 순으로 명쾌한 한국어 경어 리포트를 작성하십시오.\n"
            "확실하지 않은 팩트는 지어내지 말고 [확인 필요]로 표기하십시오."
        )
        user_prompt = (
            f"조사 요청: {task}\n\n"
            f"=== 수집된 원문 자료 ===\n{combined_evidence[:5500]}\n\n"
            f"위 자료를 바탕으로 간결하고 밀도 높은 리서치 보고서를 작성하십시오."
        )
        return await llm_call(system_prompt, user_prompt)


class StudyCoachWorker(BaseSubAgent):
    name = "StudyCoachWorker"
    description = "자격증/전공 오답 검증, 대학원 학업계획서·코드 심층 첨삭 전담 워커"

    async def run(self, task: str, llm_call: LLMCaller) -> str:
        profile_summary = life_profile.build_core_context()
        goal_note = f" (핵심 목표: {settings.USER_GOAL})" if settings.USER_GOAL else ""
        system_prompt = (
            "당신은 피루(Piru) 산하의 일회용 학업·커리어 심층 코치 워커(StudyCoachWorker)입니다.\n"
            f"{settings.USER_CALL_NAME}의 성향과 마스터 프로필{goal_note}을 고려하여 코칭하십시오.\n"
            "듣기 좋은 칭찬만 하지 말고 다음 형식으로 날카롭고 실전적인 피드백을 한국어 경어로 제공하십시오:\n"
            "1. 핵심 진단 (잘된 점 vs 치명적 약점/오류)\n"
            "2. 구체적 수정·개선안 (코드/문장/풀이 교정 포함)\n"
            "3. 오늘 바로 실행할 15분 단위 최소 액션 1~2개\n\n"
            f"[참고 마스터 프로필 요약]\n{profile_summary[:1500]}"
        )
        return await llm_call(system_prompt, task)


def quick_static_scan(code_text: str) -> List[str]:
    """코드 본문에서 흔한 보안 취약점·위험 패턴을 정적으로 사전 탐지합니다."""
    findings: List[str] = []
    patterns: List[Tuple[str, str]] = [
        (r"(?:AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{20,}|ghp_[0-9A-Za-z]{20,}|ntn_[0-9A-Za-z]{20,})", "하드코딩된 API 키/토큰 패턴 감지"),
        (r"\b(?:eval|exec)\s*\(", "동적 코드 실행(eval/exec) 사용 감지"),
        (r"shell\s*=\s*True", "subprocess shell=True 명령 인젝션 주의"),
        (r"pickle\.loads\s*\(", "안전하지 않은 역직렬화(pickle.loads) 감지"),
        (r"^\s*except\s*:\s*$", "광범위한 bare except 블록 감지"),
    ]
    for pat, label in patterns:
        if re.search(pat, code_text or "", re.MULTILINE):
            findings.append(label)
    return findings


class CodeReviewWorker(BaseSubAgent):
    name = "CodeReviewWorker"
    description = "로컬 프로젝트 폴더·특정 파일·git diff 변경 코드를 정적/심층 분석해 버그·보안·리팩토링 리포트를 작성하는 일회용 워커"

    def _resolve_targets(self, task: str) -> Tuple[List[Path], str]:
        """요청 문장에서 파일/폴더 경로를 찾거나, 없으면 git diff 및 최근 수정 파일로 폴백합니다."""
        targets: List[Path] = []

        # 1. 명시적 상대/절대 파일·폴더 경로 추출
        candidates = re.findall(r"[A-Za-z]:\\[^\s'\",]+|[A-Za-z0-9_./-]+\.(?:py|js|ts|html|css|sql|bat)", task or "")
        for raw in candidates:
            p = Path(raw)
            if not p.is_absolute():
                p = PROJECT_ROOT / raw
            if p.exists():
                if p.is_file() and p.name.lower() not in REVIEW_BLOCKED_NAMES:
                    targets.append(p)
                elif p.is_dir():
                    for child in sorted(p.rglob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
                        if any(part in REVIEW_SKIP_DIRS for part in child.parts):
                            continue
                        if child.is_file() and child.suffix.lower() in REVIEW_ALLOWED_EXTS and child.name.lower() not in REVIEW_BLOCKED_NAMES:
                            targets.append(child)
                            if len(targets) >= 5:
                                break

        # 2. git diff 수집
        diff_text = ""
        if not targets or any(k in (task or "").lower() for k in ("diff", "변경", "커밋", "수정")):
            try:
                proc = subprocess.run(
                    ["git", "diff", "--stat"],
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )
                proc_full = subprocess.run(
                    ["git", "diff"],
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )
                if proc_full.returncode == 0 and proc_full.stdout.strip():
                    diff_text = f"[git diff --stat]\n{proc.stdout.strip()}\n\n[git diff]\n{proc_full.stdout.strip()[:4500]}"
            except Exception:
                pass

        # 3. 명시적 파일도 없고 diff도 비어 있으면 최근 수정된 .py 파일 상위 3개 선택
        if not targets and not diff_text:
            py_files = [
                f for f in PROJECT_ROOT.rglob("*.py")
                if not any(part in REVIEW_SKIP_DIRS for part in f.parts)
            ]
            py_files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            targets = py_files[:3]

        return targets[:5], diff_text

    async def run(self, task: str, llm_call: LLMCaller) -> str:
        targets, diff_text = await asyncio.to_thread(self._resolve_targets, task)

        code_sections: List[str] = []
        if diff_text:
            code_sections.append(diff_text)

        for p in targets:
            try:
                rel = str(p.relative_to(PROJECT_ROOT)) if str(p).startswith(str(PROJECT_ROOT)) else str(p)
                text = p.read_text(encoding="utf-8", errors="ignore")
                code_sections.append(f"=== FILE: {rel} ===\n{text[:3000]}")
            except Exception as e:
                code_sections.append(f"=== FILE: {p} (읽기 실패: {e}) ===")

        combined = "\n\n".join(code_sections)
        if not combined.strip():
            return f"{settings.USER_CALL_NAME}, 분석할 코드 파일이나 git 변경사항을 찾지 못했습니다. 파일명(예: `server.py`, `core/brain.py`)이나 폴더 경로를 함께 알려주세요."

        static_findings = quick_static_scan(combined)
        static_block = "\n".join(f"- ⚠️ {f}" for f in static_findings) if static_findings else "- (자동 정적 스캔에서 치명적 패턴 미발견)"

        system_prompt = (
            "당신은 피루(Piru) 산하의 일회용 시니어 코드 리뷰 워커(CodeReviewWorker)입니다.\n"
            f"주어진 실제 로컬 코드와 정적 스캔 결과를 바탕으로, {settings.USER_CALL_NAME}에게 아래 4개 항목으로 명쾌한 한국어 경어 코드 리뷰 리포트를 작성하십시오:\n"
            "1. 🔴 치명적 버그 및 보안 취약점\n"
            "2. 🟡 잠재 오류 및 엣지 케이스\n"
            "3. 🟢 리팩토링·성능·가독성 개선 포인트\n"
            "4. ⚡ 지금 바로 고치면 좋은 우선순위 Top 2 (파일명·함수명 명시)\n"
            "실제 코드에 없는 파일이나 함수는 절대 지어내지 마십시오."
        )
        user_prompt = (
            f"리뷰 요청: {task}\n\n"
            f"[자동 정적 보안/패턴 스캔 결과]\n{static_block}\n\n"
            f"[수집된 코드 / Diff]\n{combined[:7000]}"
        )
        return await llm_call(system_prompt, user_prompt)
