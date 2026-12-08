"""
core/subagents/manager.py
[Track 3] 온디맨드 일회용 서브에이전트 매니저 (SubAgentManager)
- 과잉 설계 방지 원칙(PROJECT_PLAN 2-C)에 따라, 오직 대용량 리서치·심층 코칭 등
  독립 컨텍스트가 필요한 요청에서만 워커를 스폰하고 완료 즉시 메모리에서 해제합니다.
"""

import asyncio
from typing import Dict, Optional, Type

from core.event_bus import event_bus
from core.subagents.base import BaseSubAgent, LLMCaller, SubAgentResult
from core.subagents.workers import DeepResearchWorker, StudyCoachWorker, CodeReviewWorker, RepairDraftWorker
from core.subagents.gui_worker import GUIActionWorker
from core.subagents.writer_critic import WriterCriticWorker


WORKER_TRIGGERS: Dict[str, tuple] = {
    "WriterCriticWorker": (
        "교차 검증", "교차검증", "크로스 체크", "크로스체크", "더블 체크", "더블체크",
        "비평 모드", "검증해서 작성", "검증해서 써", "검토해서 작성", "초안 쓰고 검증",
        "writer critic", "writer+critic",
    ),
    "DeepResearchWorker": (
        "심층 조사", "깊이 조사", "리서치해", "리서치 해", "비교 조사",
        "비교 정리", "연구실 조사", "논문 조사", "보고서 작성", "조사 보고서",
    ),
    "CodeReviewWorker": (
        "코드 리뷰", "코드 분석", "코드 점검", "보안 점검", "버그 찾아",
        "리팩토링 분석", "프로젝트 분석", "diff 리뷰", "변경 코드 리뷰", "코드 감사",
    ),
    "StudyCoachWorker": (
        "오답 분석", "학업계획서 첨삭", "자소서 첨삭",
        "대학원 전략", "풀이 검토", "심층 코칭", "심층 첨삭",
    ),
    "GUIActionWorker": (
        "화면 조작", "직접 눌러", "직접 클릭", "마우스로", "gui로",
        "메모장 열어서", "메모장에 적어", "계산기 열어서", "설정 창 열어서", "버튼 눌러줘",
    ),
}

WORKER_CLASSES: Dict[str, Type[BaseSubAgent]] = {
    "WriterCriticWorker": WriterCriticWorker,
    "DeepResearchWorker": DeepResearchWorker,
    "CodeReviewWorker": CodeReviewWorker,
    "StudyCoachWorker": StudyCoachWorker,
    "RepairDraftWorker": RepairDraftWorker,
    "GUIActionWorker": GUIActionWorker,
}


class SubAgentManager:
    def __init__(self):
        self._active_tasks: Dict[str, asyncio.Task] = {}

    def detect_worker(self, user_message: str) -> Optional[str]:
        """발화가 Track 3 온디맨드 워커가 필요한 중량 작업인지 판별합니다 (과거 회상·질문 오탐 방지)."""
        msg = (user_message or "").strip()
        # "어제 메모장에 적어둔 거 기억나?" 같은 과거 회상/단순 질문은 GUI 실행으로 오탐하지 않음
        recall_markers = ("적어둔", "적어 놓은", "기억나", "뭐였지", "했었", "알려줬", "어디 갔")
        for worker_name, triggers in WORKER_TRIGGERS.items():
            if any(t in msg for t in triggers):
                if worker_name == "GUIActionWorker" and any(rm in msg for rm in recall_markers):
                    continue
                return worker_name
        return None

    def wants_background(self, user_message: str) -> bool:
        msg = (user_message or "").strip()
        return any(kw in msg for kw in ("백그라운드", "뒤에서", "알아서 조사해놔", "조사해 놔", "돌려놔"))

    async def run_ephemeral(
        self,
        worker_name: str,
        task: str,
        session_id: str,
        llm_call: LLMCaller,
        notify_event_bus: bool = False,
        publish_start: bool = True,
    ) -> SubAgentResult:
        """워커를 즉시 생성 → 실행 → (백그라운드일 때만 이벤트 푸시) → 즉시 소멸(Teardown)합니다."""
        worker_cls = WORKER_CLASSES.get(worker_name)
        if not worker_cls:
            return SubAgentResult(worker_name, "failed", f"알 수 없는 워커: {worker_name}", 0.0)

        if publish_start:
            await event_bus.publish(
                topic="subagent.started",
                source=worker_name,
                payload={"task": task[:200]},
                session_id=session_id,
            )

        worker = worker_cls()
        try:
            result = await worker.execute_lifecycle(task, llm_call)
        finally:
            # 작업 완료 즉시 인스턴스 참조 해제 (Ephemeral Teardown)
            del worker

        if notify_event_bus:
            await event_bus.publish(
                topic="subagent.completed",
                source=worker_name,
                payload={
                    "status": result.status,
                    "elapsed_sec": result.elapsed_sec,
                    "summary": result.summary[:1000],
                },
                session_id=session_id,
            )
        return result

    def spawn_background(
        self,
        worker_name: str,
        task: str,
        session_id: str,
        llm_call: LLMCaller,
    ) -> str:
        """백그라운드 비동기로 일회용 워커를 실행하고 즉시 task_id를 반환합니다."""
        task_id = f"{worker_name}-{len(self._active_tasks) + 1}"

        async def _runner():
            try:
                await self.run_ephemeral(
                    worker_name, task, session_id, llm_call, notify_event_bus=True
                )
            finally:
                self._active_tasks.pop(task_id, None)

        self._active_tasks[task_id] = asyncio.create_task(_runner())
        return task_id


subagent_manager = SubAgentManager()
