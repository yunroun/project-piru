"""
tools/plugins/game_coach_tool.py
[Phase 6] 게임 콘솔(닌텐도 스위치 2 등) 캡처보드 실시간 게임 코칭 플러그인 (`game_console_coach`)
- 현재 노트북 화면(캡처보드 OBS/미리보기 창)을 캡처하여 Gemini Vision으로 보스 패턴, UI 상태,
  아이템/장비, 공략 팁을 3줄 이내로 즉각 브리핑합니다.
"""

import asyncio
from typing import Dict, Any
from google import genai
from google.genai import types

from tools.base import BaseTool
from core.config import settings
from core.gui_driver import gui_driver


COACH_VISION_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
)


class GameConsoleCoachTool(BaseTool):
    @property
    def name(self) -> str:
        return "game_console_coach"

    @property
    def description(self) -> str:
        return (
            "닌텐도 스위치 2 등 게임 콘솔 캡처보드 화면(또는 PC 게임 화면)을 실시간으로 보고 "
            "현재 상황 분석, 보스 패턴, 공략 팁을 즉시 코칭합니다.\n"
            "- '지금 게임 화면 보고 공략 알려줘', '스위치 2 이 보스 어떻게 깨?'"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "게임 화면과 관련해 묻고 싶은 공략/상황 질문 (기본: '현재 화면 상황과 공략 핵심 팁')"
                }
            },
            "required": []
        }

    def _analyze_frame_sync(self, jpeg_bytes: bytes, question: str) -> str:
        client = genai.Client(api_key=settings.GEMINI_API_KEY)
        prompt = (
            "당신은 피루(Piru)의 실시간 게임 전략 코치입니다.\n"
            "첨부된 게임 화면(닌텐도 스위치 2 캡처보드 또는 PC 게임)을 보고 사용자가 플레이를 끊지 않고 "
            "바로 써먹을 수 있도록 한국어 경어로 핵심만 3줄 이내로 브리핑하십시오:\n"
            "1) 현재 화면/상황 요약 (체력·자원·적 위치 등)\n"
            "2) 지금 당장 취할 최적 행동/공략 팁\n\n"
            f"사용자 질문: {question}"
        )
        for model in COACH_VISION_MODELS:
            try:
                resp = client.models.generate_content(
                    model=model,
                    contents=[
                        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                        prompt,
                    ],
                    config=types.GenerateContentConfig(temperature=0.4),
                )
                if resp and resp.text:
                    return resp.text.strip()
            except Exception:
                continue
        return "현재 비전 분석 모델 응답이 지연되어 게임 화면을 해석하지 못했습니다."

    async def execute(self, question: str = "현재 게임 화면 상황과 공략 팁을 알려줘", **kwargs) -> Dict[str, Any]:
        if not settings.GEMINI_API_KEY or settings.GEMINI_API_KEY == "your_gemini_api_key_here":
            return {"status": "error", "message": "게임 화면 비전 코칭을 위해 GEMINI_API_KEY가 필요합니다."}

        loop = asyncio.get_running_loop()
        jpeg_bytes, ow, oh, _, _ = await loop.run_in_executor(None, gui_driver.capture_screen_jpeg, 1280)
        coaching = await loop.run_in_executor(None, self._analyze_frame_sync, jpeg_bytes, question)
        return {
            "status": "success",
            "resolution": f"{ow}x{oh}",
            "coaching": coaching,
            "message": coaching,
        }
