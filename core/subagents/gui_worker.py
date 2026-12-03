"""
core/subagents/gui_worker.py
[Phase 5 / Track 3] 범용 PC GUI 에이전트 워커 (GUIActionWorker)
- 호출 시 스폰되어 [UI 접근성 트리 스캔 + Gemini Vision 화면 관찰 → 1스텝 행동 → 결과 확인] 루프를
  최대 8스텝 수행하고, 완료 즉시 요약 보고 후 메모리에서 소멸합니다.
- Esc 키 / 마우스 모서리 비상 정지 및 결제·영구삭제 클릭 차단 가드레일이 내장되어 있습니다.
"""

import asyncio
import json
import re
import time
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from core.config import settings
from core.gui_driver import gui_driver, GUISafetyAbort
from core.subagents.base import BaseSubAgent, LLMCaller


VISION_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
    "gemini-3.8-flash",
)


class GUIActionWorker(BaseSubAgent):
    name = "GUIActionWorker"
    description = "OS 접근성 트리 + Gemini Vision 좌표 인식으로 PC 앱을 사람처럼 조작하고 종료되는 일회용 GUI 워커"
    MAX_STEPS = 5
    MAX_TOTAL_SEC = 40.0
    PER_CALL_TIMEOUT = 10.0

    def _build_step_prompt(
        self,
        goal: str,
        step_idx: int,
        active_window: str,
        elements: List[Dict[str, Any]],
        history: List[str],
    ) -> str:
        el_lines = "\n".join(
            f"  [{e['id']}] ({e['type']}) \"{e['name']}\" @ ({e['x']}, {e['y']})"
            for e in elements[:35]
        ) or "  (접근성 트리 요소 없음 — 스크린샷 시각 좌표 x_norm/y_norm 사용)"
        hist_text = "\n".join(f"  - {h}" for h in history[-5:]) or "  (아직 수행한 동작 없음)"

        return (
            f"당신은 Windows PC를 조작하는 정밀 GUI 에이전트(GUIActionWorker)입니다.\n"
            f"목표: {goal}\n"
            f"현재 스텝: {step_idx}/{self.MAX_STEPS}\n"
            f"현재 활성 창: \"{active_window}\"\n"
            f"지금까지 수행한 동작:\n{hist_text}\n\n"
            f"[1순위 UI 접근성 트리 요소 목록]\n{el_lines}\n\n"
            f"다음 1스텝 행동을 아래 JSON 형식 중 하나로만 출력하십시오 (설명 문장 금지):\n"
            f"1) 앱 실행: {{\"action\": \"open_app\", \"command\": \"notepad|calc|설정|...\", \"reason\": \"이유\"}}\n"
            f"2) 접근성 요소 클릭(최우선): {{\"action\": \"click_element\", \"element_id\": 1, \"double\": false, \"reason\": \"이유\"}}\n"
            f"3) 시각 좌표 클릭(0~1000 정규화): {{\"action\": \"click_xy\", \"x_norm\": 500, \"y_norm\": 500, \"double\": false, \"reason\": \"이유\"}}\n"
            f"4) 한글/문장 입력(붙여넣기): {{\"action\": \"type_text\", \"text\": \"입력할 내용\", \"press_enter\": false, \"reason\": \"이유\"}}\n"
            f"5) 키보드 직접 타자(계산기 수식 등): {{\"action\": \"type_keys\", \"text\": \"185*23\", \"press_enter\": true, \"reason\": \"이유\"}}\n"
            f"6) 단축키: {{\"action\": \"hotkey\", \"keys\": [\"ctrl\", \"s\"], \"reason\": \"이유\"}}\n"
            f"7) 스크롤: {{\"action\": \"scroll\", \"clicks\": -3, \"reason\": \"이유\"}}\n"
            f"8) 대기: {{\"action\": \"wait\", \"seconds\": 1.0, \"reason\": \"이유\"}}\n"
            f"9) 목표 완료: {{\"action\": \"done\", \"summary\": \"완료 내용 및 화면에서 읽은 결과 한국어 요약\"}}\n"
            f"중요 규칙:\n"
            f"- 이미 open_app으로 실행한 앱은 절대로 다시 open_app으로 중복 실행하지 마십시오! 창이 늦게 뜨면 wait 1초를 사용하십시오.\n"
            f"- 계산기(Calculator)에서는 숫자 버튼을 하나씩 누르지 말고 `type_keys`(예: `185*23`, `press_enter: true`)로 한 번에 입력한 뒤, 다음 스텝 스크린샷에서 결과 숫자를 읽어 `done`으로 보고하십시오!\n"
            f"- history에 목표한 텍스트 입력(type_text)이나 핵심 동작이 이미 완료되었다고 기록되어 있으면, 불필요하게 반복하지 말고 즉시 {{\"action\": \"done\", \"summary\": \"...\"}}을 반환하십시오!\n"
            f"- 결제·송금·영구삭제 버튼은 절대 누르지 말고 즉시 done으로 중단 보고하십시오."
        )

    async def _decide_next_action(
        self,
        client: genai.Client,
        jpeg_bytes: bytes,
        prompt: str,
    ) -> Optional[Dict[str, Any]]:
        loop = asyncio.get_running_loop()
        for model in VISION_MODELS:
            try:
                resp = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda m=model: client.models.generate_content(
                            model=m,
                            contents=[
                                types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                                prompt,
                            ],
                            config=types.GenerateContentConfig(temperature=0.1),
                        ),
                    ),
                    timeout=self.PER_CALL_TIMEOUT,
                )
                raw = (resp.text or "").strip()
                match = re.search(r"\{[\s\S]*\}", raw)
                if match:
                    return json.loads(match.group())
            except asyncio.TimeoutError:
                print(f"[GUIActionWorker Timeout] '{model}' {self.PER_CALL_TIMEOUT}초 초과 -> 다음 모델 전환")
            except Exception as e:
                print(f"[GUIActionWorker Vision Failover] '{model}' 실패: {str(e)[:60]}")
        return None

    async def run(self, task: str, llm_call: LLMCaller) -> str:
        if not settings.GEMINI_API_KEY or settings.GEMINI_API_KEY == "your_gemini_api_key_here":
            return "GUI 비전 판단을 위한 Gemini API 키가 설정되어 있지 않아 작업을 시작할 수 없습니다."

        client = genai.Client(api_key=settings.GEMINI_API_KEY)
        loop = asyncio.get_running_loop()
        history: List[str] = []
        opened_apps = set()
        last_action_sig = None
        started_at = time.time()

        try:
            for step in range(1, self.MAX_STEPS + 1):
                gui_driver.check_failsafe()
                if time.time() - started_at > self.MAX_TOTAL_SEC:
                    history.append(f"Step {step}: 전체 제한 시간({int(self.MAX_TOTAL_SEC)}초) 도달 -> 안전 자동 종료")
                    break

                # 1) 관찰: 활성 창 + UI 접근성 트리 & 선명한 활성 창 스크린샷 병렬 수집
                active_win = gui_driver.get_active_window_title()
                elements, (jpeg_bytes, orig_w, orig_h, off_x, off_y) = await asyncio.gather(
                    loop.run_in_executor(None, gui_driver.scan_ui_elements, 45),
                    loop.run_in_executor(None, gui_driver.capture_screen_jpeg, 1280),
                )

                # 2) 판단: Gemini Vision + 접근성 트리 하이브리드 결정 (모델당 10초 하드 타임아웃)
                prompt = self._build_step_prompt(task, step, active_win, elements, history)
                decision = await self._decide_next_action(client, jpeg_bytes, prompt)
                if not decision or not isinstance(decision, dict):
                    history.append(f"Step {step}: 비전 판단 응답 실패")
                    break

                act = str(decision.get("action", "")).lower().strip()
                reason = str(decision.get("reason", ""))
                print(f"[GUIActionWorker] Step {step}/{self.MAX_STEPS} -> {act} ({reason[:40]})")

                if act == "done":
                    summary = decision.get("summary") or "요청하신 화면 조작을 완료했습니다."
                    trace = "\n".join(f"  - {h}" for h in history)
                    return f"{summary}\n\n[수행 스텝 기록]\n{trace or '  - 즉시 완료 확인'}"

                # 동일 동작 연속 반복(무한 루프) 즉시 차단
                cur_sig = (act, str(decision.get("text", "")), str(decision.get("command", "")), str(decision.get("element_id", "")))
                if cur_sig == last_action_sig and act in ("type_text", "open_app", "wait"):
                    history.append(f"Step {step}: 동일 동작({act}) 반복 감지 -> 작업 완료로 자동 종료")
                    break
                last_action_sig = cur_sig

                # 3) 행동 실행 (안전 가드레일 검증 후 수행)
                if act == "open_app":
                    cmd = str(decision.get("command", "")).strip()
                    cmd_key = cmd.lower().replace(".exe", "")
                    if cmd_key in opened_apps:
                        await asyncio.sleep(0.8)
                        history.append(f"Step {step}: '{cmd}' 중복 실행 차단 -> 창 로딩 대기")
                    else:
                        opened_apps.add(cmd_key)
                        await loop.run_in_executor(None, gui_driver.open_app, cmd)
                        history.append(f"Step {step}: 앱 실행 '{cmd}' ({reason})")

                elif act == "click_element":
                    el_id = int(decision.get("element_id", -1))
                    target_el = next((e for e in elements if int(e.get("id", -1)) == el_id), None)
                    if not target_el:
                        history.append(f"Step {step}: 요소 ID {el_id} 미발견 -> 재관찰")
                        continue
                    gui_driver.check_label_safety(target_el.get("name", ""))
                    await loop.run_in_executor(
                        None, gui_driver.click, int(target_el["x"]), int(target_el["y"]), bool(decision.get("double", False))
                    )
                    history.append(f"Step {step}: 요소 클릭 [{target_el['type']}] '{target_el['name']}' ({reason})")

                elif act == "click_xy":
                    x_px = off_x + int(max(5, min(orig_w - 6, float(decision.get("x_norm", 500)) / 1000.0 * orig_w)))
                    y_px = off_y + int(max(5, min(orig_h - 6, float(decision.get("y_norm", 500)) / 1000.0 * orig_h)))
                    gui_driver.check_label_safety(reason)
                    await loop.run_in_executor(
                        None, gui_driver.click, x_px, y_px, bool(decision.get("double", False))
                    )
                    history.append(f"Step {step}: 시각 좌표 클릭 ({x_px}, {y_px}) ({reason})")

                elif act == "type_keys":
                    txt = str(decision.get("text", ""))
                    press_enter = bool(decision.get("press_enter", True))
                    await loop.run_in_executor(None, gui_driver.type_keys, txt, press_enter)
                    history.append(f"Step {step}: 키보드 직접 입력 \"{txt}\" (Enter={press_enter}) ({reason})")

                elif act == "type_text":
                    txt = str(decision.get("text", ""))
                    press_enter = bool(decision.get("press_enter", False))
                    await loop.run_in_executor(None, gui_driver.type_text, txt, press_enter)
                    history.append(f"Step {step}: 텍스트 입력 \"{txt[:30]}\" ({reason})")
                    # 단순 "열어서 ~ 적어줘" 요청은 텍스트 입력 직후 추가 스텝 없이 즉시 깔끔하게 종료
                    if not any(k in task for k in ("저장", "보내", "전송", "닫아", "그리고", "다음")):
                        trace = "\n".join(f"  - {h}" for h in history)
                        return f"요청하신 대로 \"{txt}\" 입력을 완료하고 워커를 즉시 종료했습니다.\n\n[수행 스텝 기록]\n{trace}"

                elif act == "hotkey":
                    keys = decision.get("keys") or []
                    await loop.run_in_executor(None, gui_driver.hotkey, keys)
                    history.append(f"Step {step}: 단축키 {'+'.join(keys)} ({reason})")

                elif act == "scroll":
                    clicks = int(decision.get("clicks", -3))
                    await loop.run_in_executor(None, gui_driver.scroll, clicks)
                    history.append(f"Step {step}: 스크롤 {clicks} ({reason})")

                elif act == "wait":
                    sec = min(2.0, max(0.2, float(decision.get("seconds", 0.8))))
                    await asyncio.sleep(sec)
                    history.append(f"Step {step}: {sec}초 대기 ({reason})")

                await asyncio.sleep(0.35)

            trace = "\n".join(f"  - {h}" for h in history)
            return f"GUI 조작을 마치고 워커를 안전하게 종료했습니다.\n\n[수행 기록]\n{trace}"

        except GUISafetyAbort as abort_err:
            trace = "\n".join(f"  - {h}" for h in history)
            return f"🛡️ **[GUI 안전 정지]** {abort_err}\n\n[중단 전 수행 기록]\n{trace or '  - 없음'}"
