"""
tools/base.py
피루의 모든 도구(플러그인)가 따라야 할 표준 인터페이스(BaseTool)를 정의합니다.
새로운 기능을 만들 때는 이 규격만 맞추면 피루가 자동으로 능력을 습득합니다.
"""

from abc import ABC, abstractmethod
from typing import Dict, Any

class BaseTool(ABC):
    """모든 도구 플러그인의 부모 클래스"""

    @property
    @abstractmethod
    def name(self) -> str:
        """도구의 고유 영문 이름 (예: 'web_search', 'get_current_time')"""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """
        도구가 무엇을 하는지, 언제 써야 하는지 LLM에게 알려주는 설명문.
        피루는 이 설명을 읽고 어떤 도구를 쓸지 스스로 판단합니다.
        """
        pass

    @property
    @abstractmethod
    def parameters_schema(self) -> Dict[str, Any]:
        """
        도구가 실행될 때 필요한 입력 인자들의 JSON Schema.
        예: {'type': 'object', 'properties': {'query': {'type': 'string', 'description': '검색어'}}, 'required': ['query']}
        """
        pass

    @abstractmethod
    async def execute(self, **kwargs) -> Any:
        """도구가 실제로 수행할 파이썬 비동기 작업 로직"""
        pass

