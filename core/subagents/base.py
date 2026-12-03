"""
core/subagents/base.py
[Track 3] 온디맨드 일회용 서브에이전트 베이스 클래스 (Ephemeral Worker Base)
- 호출 시 독립 컨텍스트로 생성되어 중량/전문 작업을 수행하고,
  최종 요약 결과(SubAgentResult)만 피루에게 보고한 뒤 즉시 소멸합니다.
"""

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Awaitable, Callable


LLMCaller = Callable[[str, str], Awaitable[str]]


@dataclass
class SubAgentResult:
    worker_name: str
    status: str  # "completed" | "failed"
    summary: str
    elapsed_sec: float


class BaseSubAgent(ABC):
    name: str = "base_worker"
    description: str = ""

    @abstractmethod
    async def run(self, task: str, llm_call: LLMCaller) -> str:
        """독립 컨텍스트에서 작업을 수행하고 요약 결과 문자열을 반환합니다."""
        raise NotImplementedError

    async def execute_lifecycle(self, task: str, llm_call: LLMCaller) -> SubAgentResult:
        """스폰 → 실행 → 예외 안전 처리 → 자동 종료 수명주기를 관리합니다."""
        started = time.time()
        try:
            summary = await self.run(task, llm_call)
            elapsed = round(time.time() - started, 2)
            return SubAgentResult(
                worker_name=self.name,
                status="completed",
                summary=summary.strip(),
                elapsed_sec=elapsed,
            )
        except Exception as e:
            elapsed = round(time.time() - started, 2)
            return SubAgentResult(
                worker_name=self.name,
                status="failed",
                summary=f"[{self.name}] 작업 수행 중 오류가 발생했습니다: {e}",
                elapsed_sec=elapsed,
            )
