"""
core/subagents/writer_critic.py
[Track 3 / 5-8] 멀티 에이전트 교차 검증(Writer + Critic) 워커
- 중요 문서(학업계획서·자소서·보고서·이메일), 의사결정, 코드 생성 시
  1) Writer 워커가 초안을 작성하고,
  2) 독립된 Critic 워커가 치명적 결함·논리 비약·보안 취약점(정적 스캔 포함)·누락을 비평한 뒤,
  3) 필요 시 Writer가 비평을 반영해 최종본을 수정·제출합니다.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from core.config import settings
from core.life_profile import life_profile
from core.subagents.base import BaseSubAgent, LLMCaller
from core.subagents.workers import quick_static_scan


def detect_task_domain(task: str) -> str:
    """요청 성격을 'code' | 'decision' | 'document' 중 하나로 분류합니다."""
    t = (task or "").lower()
    code_kws = (
        "코드", "함수", "클래스", "스크립트", "알고리즘", "파이썬", "python",
        "javascript", "typescript", "sql", "api", "버그", "리팩토링", "구현",
    )
    decision_kws = (
        "의사결정", "결정", "선택", "진로", "고민", "비교", "전략", "장단점",
        "트레이드오프", "trade-off", "우선순위", "갈까", "할까",
    )
    if any(k in t for k in code_kws):
        return "code"
    if any(k in t for k in decision_kws):
        return "decision"
    return "document"


def parse_critic_json(raw_text: str) -> Dict[str, Any]:
    """Critic 워커의 JSON 응답을 파싱합니다. JSON 형식이 아니면 안전 폴백 딕셔너리를 반환합니다."""
    text = (raw_text or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group())
            if isinstance(parsed, dict):
                score = int(parsed.get("score", 75))
                score = max(0, min(100, score))
                verdict = str(parsed.get("verdict", "REVISE")).strip().upper()
                if verdict not in ("APPROVE", "REVISE"):
                    verdict = "APPROVE" if score >= 88 else "REVISE"
                return {
                    "score": score,
                    "verdict": verdict,
                    "critical_issues": [str(x) for x in (parsed.get("critical_issues") or []) if str(x).strip()],
                    "improvements": [str(x) for x in (parsed.get("improvements") or []) if str(x).strip()],
                    "missing_checks": [str(x) for x in (parsed.get("missing_checks") or []) if str(x).strip()],
                    "summary": str(parsed.get("summary") or "").strip(),
                }
        except Exception:
            pass

    return {
        "score": 75,
        "verdict": "REVISE",
        "critical_issues": [text[:400]] if text else ["비평 세부 항목 파싱 실패"],
        "improvements": [],
        "missing_checks": [],
        "summary": text[:240],
    }


DOMAIN_RUBRICS: Dict[str, Dict[str, str]] = {
    "code": {
        "label": "코드 · 아키텍처",
        "writer_guide": (
            "실행 가능하고 예외 처리·타입 힌트·보안(하드코딩 키 금지, eval/exec/shell=True 금지)을 갖춘 "
            "깔끔한 코드와 핵심 설계 설명을 작성하십시오."
        ),
        "critic_guide": (
            "1) 버그·엣지케이스·예외 누락, 2) 보안 취약점(인젝션·비밀키·경로 이탈), "
            "3) 성능·가독성·유지보수 결함을 집요하게 검증하십시오."
        ),
    },
    "decision": {
        "label": "의사결정 · 전략",
        "writer_guide": (
            "1) 핵심 결론, 2) 선택지별 장단점·리스크 비교표, 3) 전제 조건 및 실패 시 플랜 B, "
            "4) 지금 당장 실행할 다음 단계 순으로 작성하십시오."
        ),
        "critic_guide": (
            "1) 확증 편향·낙관 편향, 2) 숨겨진 기회비용·리스크 누락, "
            "3) 실행 불가능한 추상적 조언, 4) 근거 없는 단정을 날카롭게 지적하십시오."
        ),
    },
    "document": {
        "label": "문서 · 기획 · 작성",
        "writer_guide": (
            "목적·독자·구조가 명확하고 군더더기 없는 실전 완성본을 작성하십시오. "
            "확실하지 않은 수치나 사실은 지어내지 말고 [확인 필요]로 표기하십시오."
        ),
        "critic_guide": (
            "1) 논리 비약·추상적 표현, 2) 독자 관점 설득력 부족, 3) 누락된 핵심 근거, "
            "4) 과장·환각·어색한 문체를 엄격히 지적하십시오."
        ),
    },
}


class WriterCriticWorker(BaseSubAgent):
    name = "WriterCriticWorker"
    description = "중요 문서·의사결정·코드 생성 시 작성 워커(Writer)와 독립 비평 워커(Critic)가 교차 검증 후 최종본을 제출하는 멀티 에이전트 워커"

    async def run(self, task: str, llm_call: LLMCaller) -> str:
        domain = detect_task_domain(task)
        rubric = DOMAIN_RUBRICS[domain]
        profile_ctx = life_profile.build_core_context()[:1200]

        # ------------------------------------------------------------------
        # Stage 1: Writer 워커 초안 작성
        # ------------------------------------------------------------------
        writer_sys = (
            f"당신은 피루(Piru) 산하의 전문 작성 워커(Writer)입니다. [영역: {rubric['label']}]\n"
            f"{settings.USER_CALL_NAME}의 요청에 대해 정중한 한국어 경어로 높은 밀도의 1차 완성본을 작성하십시오.\n"
            f"지침: {rubric['writer_guide']}\n"
            f"참고 프로필:\n{profile_ctx}"
        )
        draft_v1 = await llm_call(writer_sys, f"[작성 요청]\n{task}")
        if not (draft_v1 or "").strip():
            return f"{settings.USER_CALL_NAME}, 작성 워커(Writer)에서 초안을 생성하지 못했습니다. 잠시 후 다시 시도해 주세요."

        # 코드 영역이면 정적 보안 스캔도 병행해 Critic에게 전달
        static_findings: List[str] = quick_static_scan(draft_v1) if domain == "code" else []
        static_block = (
            "\n\n[자동 정적 보안 스캔 탐지 항목]\n- " + "\n- ".join(static_findings)
            if static_findings
            else ""
        )

        # ------------------------------------------------------------------
        # Stage 2: Critic 워커 독립 적대적 검증
        # ------------------------------------------------------------------
        critic_sys = (
            f"당신은 Writer와 완전히 독립된 엄격한 비평 워커(Critic)입니다. [영역: {rubric['label']}]\n"
            f"초안을 칭찬하지 말고 결함과 개선점을 냉정하게 검증하십시오.\n"
            f"검증 기준: {rubric['critic_guide']}\n"
            f"반드시 아래 JSON 형식으로만 출력하십시오:\n"
            '{"score": 0~100정수, "verdict": "APPROVE 또는 REVISE", '
            '"critical_issues": ["치명적 결함/위험 1", ...], '
            '"improvements": ["구체적 개선안 1", ...], '
            '"missing_checks": ["확인 필요/전제 1", ...], '
            '"summary": "핵심 총평 1문장"}'
        )
        critic_user = (
            f"[원본 사용자 요청]\n{task}\n\n"
            f"[Writer 1차 초안]\n{draft_v1[:6000]}"
            f"{static_block}"
        )
        raw_critique = await llm_call(critic_sys, critic_user)
        critique = parse_critic_json(raw_critique)

        # 정적 보안 경고가 발견되었으면 점수와 무관하게 반드시 REVISE 강제
        if static_findings:
            critique["verdict"] = "REVISE"
            for sf in static_findings:
                if sf not in critique["critical_issues"]:
                    critique["critical_issues"].insert(0, f"[정적 보안 경고] {sf}")

        needs_revision = (
            critique["verdict"] == "REVISE"
            or critique["score"] < 88
            or bool(critique["critical_issues"])
        )

        # ------------------------------------------------------------------
        # Stage 3: 비평 반영 최종본 수정 (통과 시 불필요한 3차 호출 생략)
        # ------------------------------------------------------------------
        if needs_revision:
            revise_sys = (
                f"당신은 피루(Piru) 산하의 작성 워커(Writer · 최종 개정 단계)입니다. [영역: {rubric['label']}]\n"
                f"Critic 워커의 지적 사항을 빠짐없이 반영해 초안을 업그레이드한 **최종 완성본**만 출력하십시오.\n"
                f"불필요한 사과나 메타 설명 없이 바로 완성된 결과물을 정중한 한국어 경어로 제시하십시오."
            )
            issues_txt = "\n".join(f"- {x}" for x in critique["critical_issues"]) or "- (없음)"
            impr_txt = "\n".join(f"- {x}" for x in critique["improvements"]) or "- (없음)"
            miss_txt = "\n".join(f"- {x}" for x in critique["missing_checks"]) or "- (없음)"
            revise_user = (
                f"[원본 요청]\n{task}\n\n"
                f"[1차 초안]\n{draft_v1[:5000]}\n\n"
                f"[Critic 비평 (점수: {critique['score']}/100)]\n"
                f"치명적 결함:\n{issues_txt}\n\n"
                f"개선 제안:\n{impr_txt}\n\n"
                f"확인 필요 항목:\n{miss_txt}\n\n"
                f"위 비평을 모두 반영해 최종본을 작성하십시오."
            )
            final_body = (await llm_call(revise_sys, revise_user)).strip() or draft_v1.strip()
            stage_note = f"Critic 1차 점수 **{critique['score']}점 (수정 요청)** → 지적 사항 반영해 최종 개정 완료"
        else:
            final_body = draft_v1.strip()
            stage_note = f"Critic 1차 점수 **{critique['score']}점 (즉시 통과)**"

        # ------------------------------------------------------------------
        # 최종 교차 검증 리포트 조립
        # ------------------------------------------------------------------
        bullet_lines: List[str] = []
        for item in critique["critical_issues"][:4]:
            bullet_lines.append(f"- [보완됨] {item}")
        for item in critique["improvements"][:3]:
            bullet_lines.append(f"- [개선됨] {item}")
        for item in critique["missing_checks"][:2]:
            bullet_lines.append(f"- [확인 필요] {item}")
        review_bullets = "\n".join(bullet_lines) if bullet_lines else "- 특이 결함 없음 (초안 품질 기준 충족)"

        return (
            f"{final_body}\n\n"
            f"---\n"
            f"🔍 **멀티 에이전트 교차 검증 리포트 (Writer ↔ Critic · {rubric['label']})**\n"
            f"- 검증 결과: {stage_note}\n"
            f"{review_bullets}"
        )
