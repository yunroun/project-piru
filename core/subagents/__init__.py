"""
core/subagents/__init__.py
[Track 3] 온디맨드 일회용 서브에이전트 패키지
"""

from core.subagents.base import BaseSubAgent, SubAgentResult
from core.subagents.manager import subagent_manager

__all__ = ["BaseSubAgent", "SubAgentResult", "subagent_manager"]
