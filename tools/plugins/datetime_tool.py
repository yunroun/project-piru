"""
tools/plugins/datetime_tool.py
현재 시스템의 정확한 날짜, 시간, 요일을 확인하는 도구 플러그인입니다.
"""

from datetime import datetime
from typing import Dict, Any
from tools.base import BaseTool

class DateTimeTool(BaseTool):
    @property
    def name(self) -> str:
        return "get_current_datetime"

    @property
    def description(self) -> str:
        return "현재의 정확한 날짜, 시간, 요일을 조회합니다. 사용자가 '오늘 며칠이야?', '지금 몇 시야?', '무슨 요일이야?' 등을 물어볼 때 사용합니다."

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {},
            "required": []
        }

    async def execute(self, **kwargs) -> Dict[str, str]:
        now = datetime.now()
        weekdays = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"]
        weekday_str = weekdays[now.weekday()]
        
        return {
            "datetime": now.strftime("%Y년 %m월 %d일 %H시 %M분 %S초"),
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "weekday": weekday_str
        }

