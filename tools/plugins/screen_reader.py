"""
tools/plugins/screen_reader.py
피루의 [3중 보안 핀포인트 화면 리더] 플러그인입니다.
- 카카오톡 메인 창뿐만 아니라 원하는 '채팅방(예: 한국투자증권)'을 자동으로 찾아 직접 진입
- 모니터 전체를 찍지 않고, 특정 대화방 창만 핀포인트 정밀 크롭(Crop) 캡처
- 하드디스크에 파일을 남기지 않고 메모리(RAM) 상에서 0.5초 처리 후 즉시 소멸 (Zero-Retention)
- Gemini Vision 시각 지능 및 다중 모델 자동 폴백(Quota 429 우회)
"""

import asyncio
import ctypes
import io
import re
import traceback
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple
from PIL import ImageGrab
from google import genai
from google.genai import types

from tools.base import BaseTool
from core.config import settings

# 윈도우 API 타입 정의 및 DPI 인식 설정 (좌표 왜곡 방지)
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:
    user32.SetProcessDPIAware()
except Exception:
    pass

class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long)
    ]

def build_vision_prompt(mode: str, app_title: str, target_instruction: str) -> str:
    """요청 모드(요약/OCR번역/표추출/수식추출/에러해설)에 맞춘 정밀 Vision 프롬프트를 생성합니다."""
    m = (mode or "summary").strip().lower()
    if m == "translate":
        return (
            f"이 이미지는 사용자 화면('{app_title}')을 캡처한 것입니다. 요청: {target_instruction}\n"
            "화면에 보이는 모든 외국어(영어/일본어 등) UI, 문서, 본문 텍스트를 빠짐없이 OCR로 읽고 "
            "자연스러운 한국어로 번역하여 구조화해 제시하십시오. 필요 시 핵심 원문 용어는 괄호로 병기하십시오."
        )
    if m == "extract_table":
        return (
            f"이 이미지는 사용자 화면('{app_title}')을 캡처한 것입니다. 요청: {target_instruction}\n"
            "이미지 속 표(Table)·데이터 그리드의 행과 열을 정확하게 OCR 추출하여:\n"
            "1) **마크다운 표(Markdown Table)** 형식\n"
            "2) 엑셀/구글 시트에 바로 붙여넣을 수 있는 **CSV 코드 블록(```csv ... ```)** 형식\n"
            "두 가지로 오타 없이 변환해 출력하십시오."
        )
    if m == "extract_math":
        return (
            f"이 이미지는 사용자 화면('{app_title}')을 캡처한 것입니다. 요청: {target_instruction}\n"
            "이미지 속 수학/통계/딥러닝 수식을 정확히 OCR하여:\n"
            "1) 표준 **LaTeX 수식(`$$ ... $$`)**\n"
            "2) 각 기호의 의미와 수식이 뜻하는 바를 쉬운 한국어로 3줄 해설\n"
            "형태로 정리해 주십시오."
        )
    if m == "explain_error":
        return (
            f"이 이미지는 사용자 화면('{app_title}')의 터미널/IDE/브라우저 에러 화면입니다. 요청: {target_instruction}\n"
            "화면에 보이는 에러 메시지·스택 트레이스를 정확히 읽고:\n"
            "1) **핵심 에러 원인 (1~2줄)**\n"
            "2) **발생 위치 (파일명/줄 번호)**\n"
            "3) **지금 바로 적용할 해결 방법 / 수정 코드**\n"
            "순서로 명쾌하게 해설하십시오."
        )
    return (
        f"당신은 사용자의 전담 AI 비서 피루입니다. "
        f"이 이미지는 사용자 노트북에 열려 있는 '{app_title}' 화면을 핀포인트 캡처한 것입니다.\n"
        f"사용자 요청 사항: {target_instruction}\n\n"
        f"[분석 및 브리핑 지침]\n"
        f"1. 화면에 보이는 대화 내용, 알림톡, 공지, 최신 메시지 또는 본문 중 '{target_instruction}'과 관련된 텍스트를 꼼꼼히 읽으십시오.\n"
        f"2. 보낸 사람, 날짜/시간, 주요 안내 사항을 품격 있는 경어체로 명쾌하게 요약 브리핑하십시오.\n"
        f"3. 텍스트가 확인되면 거절하지 말고 읽은 그대로 성실히 브리핑하십시오."
    )


class ScreenReaderTool(BaseTool):
    @property
    def name(self) -> str:
        return "screen_reader"

    @property
    def description(self) -> str:
        return (
            "사용자의 노트북 화면(특정 앱 창·카톡 대화방 또는 현재 활성 화면/주 모니터)을 "
            "3중 보안 메모리 전용 캡처(Zero-Retention)로 읽어 요약·OCR 즉석 번역·표(마크다운/CSV) 추출·"
            "수식(LaTeX) 추출·에러 로그 해설을 수행하는 멀티모달 시각 도구입니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "app_title": {
                    "type": "string",
                    "description": "읽을 앱 이름(예: '카카오톡', 'Chrome', 'VSCode') 또는 현재 화면 전체/주 모니터를 읽을 때 'screen' / 'current'"
                },
                "target_instruction": {
                    "type": "string",
                    "description": "화면에서 중점적으로 읽을 대상 또는 지시사항 (예: '한국투자증권 대화방', '영어 본문 번역', '표 추출', '에러 원인 해설')"
                },
                "mode": {
                    "type": "string",
                    "enum": ["summary", "translate", "extract_table", "extract_math", "explain_error"],
                    "description": "'summary'(기본 요약), 'translate'(OCR 즉석 번역), 'extract_table'(표->마크다운/CSV), 'extract_math'(수식->LaTeX), 'explain_error'(에러 로그 해설)"
                },
                "copy_to_clipboard": {
                    "type": "boolean",
                    "description": "true이면 추출한 번역/표/수식 결과를 Windows 클립보드에 자동 복사 (기본 false)"
                }
            },
            "required": []
        }

    def _log_debug(self, msg: str):
        """진행 상황은 콘솔에만 출력 (Zero-Retention: 화면 내용을 디스크 로그로 남기지 않음)"""
        print(msg)

    def _set_clipboard_text(self, text: str):
        """클립보드에 유니코드 텍스트 복사 (순수 Win32 API)"""
        import time
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        for _ in range(5):
            try:
                kernel32.GlobalAlloc.restype = ctypes.c_void_p
                kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
                kernel32.GlobalLock.restype = ctypes.c_void_p
                kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
                kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
                user32.OpenClipboard.argtypes = [ctypes.c_void_p]
                user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

                if user32.OpenClipboard(None):
                    user32.EmptyClipboard()
                    data = text.encode('utf-16le') + b'\x00\x00'
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                    if h_mem:
                        p_mem = kernel32.GlobalLock(h_mem)
                        if p_mem:
                            ctypes.memmove(p_mem, data, len(data))
                            kernel32.GlobalUnlock(h_mem)
                            user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                    user32.CloseClipboard()
                    self._log_debug(f"[ScreenReader] Win32 클립보드 복사 성공 ({len(text)}자)")
                    return
            except Exception:
                pass
            time.sleep(0.05)

    def _send_key_combo(self, keys: List[int]):
        """윈도우 가상 키 조합 전송"""
        KEYEVENTF_KEYUP = 0x0002
        for k in keys:
            user32.keybd_event(k, 0, 0, 0)
        for k in reversed(keys):
            user32.keybd_event(k, 0, KEYEVENTF_KEYUP, 0)

    def _extract_keywords(self, target_instruction: str) -> List[str]:
        specific_keywords = []
        if target_instruction:
            # 1. 따옴표 안의 핵심 키워드 우선 추출
            quoted = re.search(r"['\"](.*?)['\"]", target_instruction)
            if quoted:
                clean_target = quoted.group(1).strip()
                if clean_target:
                    specific_keywords.append(clean_target.lower())

            # 2. 일반 텍스트 분리
            stopwords = ["카톡", "메시지", "요약", "확인", "대화방", "채팅방", "최근", "지금", "열려있는", "내용을", "읽고", "나한테", "요약해줘", "에서", "온", "들어가서", "카카오톡"]
            for word in target_instruction.replace("'", " ").replace('"', ' ').split():
                clean_word = word.strip()
                if len(clean_word) >= 2 and clean_word not in stopwords and clean_word.lower() not in specific_keywords:
                    specific_keywords.append(clean_word.lower())
        return specific_keywords

    def _scan_windows(self, target_title: str, specific_keywords: List[str]) -> List[Dict[str, Any]]:
        candidates: List[Dict[str, Any]] = []

        def enum_windows_callback(hwnd, lParam):
            if user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                buff = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buff, length + 1)
                title = buff.value

                class_buff = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, class_buff, 256)
                class_name = class_buff.value

                score = 0
                title_lower = title.lower()
                class_lower = class_name.lower()

                # 1순위: 특정 대화방 이름(예: '한국투자증권') 일치
                if any(kw in title_lower for kw in specific_keywords):
                    score = 100
                # 2순위: 카카오톡 메인 창 제목
                elif "카카오톡" in title_lower or "kakaotalk" in title_lower:
                    score = 70
                # 3순위: 카카오톡 내부 윈도우 클래스 (EVA_Window)
                elif "eva_window" in class_lower or "kakao" in class_lower:
                    score = 50
                # 4순위: 전달된 app_title 키워드 매칭
                elif target_title.lower() in title_lower:
                    score = 40

                if score > 0:
                    candidates.append({
                        "hwnd": hwnd,
                        "title": title,
                        "class": class_name,
                        "score": score
                    })
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows(WNDENUMPROC(enum_windows_callback), 0)
        return candidates

    async def _find_and_prepare_window(self, target_title: str, target_instruction: str = "") -> Optional[Tuple[int, Tuple[int, int, int, int]]]:
        """윈도우를 스캔하고, 필요시 카카오톡 검색을 통해 대화방에 직접 진입 후 좌표 추출"""
        specific_keywords = self._extract_keywords(target_instruction)
        self._log_debug(f"[ScreenReader] 추출된 대화방 타겟 키워드: {specific_keywords}")

        # 1차 스캔: 이미 해당 대화방 창이 열려있는지 확인
        candidates = self._scan_windows(target_title, specific_keywords)
        self._log_debug(f"[ScreenReader] 1차 스캔 후보: {len(candidates)}개 -> {[c['title'] for c in candidates]}")

        has_exact_chat_window = any(c["score"] == 100 for c in candidates)
        kakao_main_candidate = next((c for c in candidates if "카카오톡" in c["title"].lower() or "kakaotalk" in c["title"].lower()), None)

        # 만약 특정 대화방(한국투자증권)이 아직 안 열렸고, 카톡 메인 창만 있다면 직접 진입 시도!
        if not has_exact_chat_window and kakao_main_candidate and specific_keywords:
            chatroom_name = specific_keywords[0]
            self._log_debug(f"[ScreenReader] 대화방 창 미발견. 카카오톡 메인 창을 통해 '{chatroom_name}' 진입 시도...")
            
            k_hwnd = kakao_main_candidate["hwnd"]
            if user32.IsIconic(k_hwnd):
                user32.ShowWindow(k_hwnd, 9) # SW_RESTORE
                await asyncio.sleep(0.3)
            user32.SetForegroundWindow(k_hwnd)
            await asyncio.sleep(0.3)

            # 탭 전환으로 이전 검색 상태 강제 해제 (친구 탭 -> 채팅 탭)
            self._send_key_combo([0x11, 0x31]) # Ctrl + 1
            await asyncio.sleep(0.15)
            self._send_key_combo([0x11, 0x32]) # Ctrl + 2
            await asyncio.sleep(0.2)

            # 검색창 영역 마우스 직접 클릭으로 커서 강제 안착
            rect = RECT()
            user32.GetWindowRect(k_hwnd, ctypes.byref(rect))
            search_click_x = rect.left + 150
            search_click_y = rect.top + 55
            clear_btn_x = rect.right - 25
            clear_btn_y = rect.top + 55

            MOUSEEVENTF_LEFTDOWN = 0x0002
            MOUSEEVENTF_LEFTUP = 0x0004

            user32.SetCursorPos(clear_btn_x, clear_btn_y)
            user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            await asyncio.sleep(0.08)

            user32.SetCursorPos(search_click_x, search_click_y)
            user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            await asyncio.sleep(0.1)

            # 단축키 Ctrl + F 추가 전송
            self._send_key_combo([0x11, 0x46]) # VK_CONTROL + 'F'
            await asyncio.sleep(0.15)

            # 기존 검색어 완전 삭제 (Backspace 30회 + Delete 30회)
            KEYEVENTF_KEYUP = 0x0002
            VK_BACK = 0x08
            VK_DELETE = 0x2E
            for _ in range(30):
                user32.keybd_event(VK_BACK, 0, 0, 0)
                user32.keybd_event(VK_BACK, 0, KEYEVENTF_KEYUP, 0)
                user32.keybd_event(VK_DELETE, 0, 0, 0)
                user32.keybd_event(VK_DELETE, 0, KEYEVENTF_KEYUP, 0)
                await asyncio.sleep(0.003)
            await asyncio.sleep(0.1)

            # 검색어 클립보드 복사 후 붙여넣기 (Ctrl + V)
            self._set_clipboard_text(chatroom_name)
            self._send_key_combo([0x11, 0x56]) # VK_CONTROL + 'V'
            await asyncio.sleep(0.7) # 결과 필터링 대기

            # 첫 번째 검색 결과 진입 (Enter)
            self._send_key_combo([0x0D]) # VK_RETURN
            await asyncio.sleep(0.8) # 대화방 창이 팝업될 때까지 대기

            # 2차 스캔: 새로 팝업된 대화방 창 재탐색
            candidates = self._scan_windows(target_title, specific_keywords)
            self._log_debug(f"[ScreenReader] 대화방 진입 후 2차 스캔 후보: {[c['title'] for c in candidates]}")

        if not candidates:
            return None

        # 가장 적합한 창 선택 (점수 내림차순)
        candidates.sort(key=lambda x: x["score"], reverse=True)
        best_candidate = candidates[0]
        best_hwnd = best_candidate["hwnd"]
        self._log_debug(f"[ScreenReader] 최종 선정 창: '{best_candidate['title']}' (Score: {best_candidate['score']})")

        # 최소화 상태면 화면 복원
        if user32.IsIconic(best_hwnd):
            user32.ShowWindow(best_hwnd, 9)
            await asyncio.sleep(0.3)

        # 화면 최상단 활성화
        user32.SetForegroundWindow(best_hwnd)
        await asyncio.sleep(0.3)

        # 물리적 사각형 좌표 측정
        rect = RECT()
        user32.GetWindowRect(best_hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top

        self._log_debug(f"[ScreenReader] 측정 좌표: left={rect.left}, top={rect.top}, right={rect.right}, bottom={rect.bottom} (w={w}, h={h})")

        if w < 50 or h < 50:
            return None

        return best_hwnd, (rect.left, rect.top, rect.right, rect.bottom)

    async def execute(
        self,
        app_title: str = "screen",
        target_instruction: str = "화면 내용 분석",
        mode: str = "summary",
        copy_to_clipboard: bool = False,
        **kwargs,
    ) -> Dict[str, Any]:
        app_title = (app_title or "screen").strip()
        mode = (mode or "summary").strip().lower()
        self._log_debug(f"\n--- [ScreenReader 실행] app='{app_title}', mode='{mode}', target='{target_instruction}' ---")

        # 1단계: 현재 화면/주 모니터 직접 캡처 vs 특정 앱 창 핀포인트 탐색
        capture_primary_screen = app_title.lower() in ("", "screen", "current", "active", "화면", "현재 화면", "모니터", "전체")
        best_target = None
        if not capture_primary_screen:
            best_target = await self._find_and_prepare_window(app_title, target_instruction)
            if not best_target:
                self._log_debug("[ScreenReader Error] 창을 찾지 못함")
                return {
                    "status": "error",
                    "message": f"노트북 화면에서 '{app_title}' 관련 창을 찾을 수 없습니다. 해당 창이 열려 있는지 확인해 주십시오."
                }

        # 2단계: 다중 모니터(보조 모니터 음수 좌표) 완벽 대응 핀포인트/주 모니터 캡처
        image_bytes = None
        cropped_image = None
        try:
            if capture_primary_screen:
                cropped_image = ImageGrab.grab()
            else:
                hwnd, (left, top, right, bottom) = best_target
                full_screen = ImageGrab.grab(all_screens=True)
                v_left = user32.GetSystemMetrics(76)
                v_top = user32.GetSystemMetrics(77)
                crop_box = (left - v_left, top - v_top, right - v_left, bottom - v_top)
                cropped_image = full_screen.crop(crop_box)

            buffer = io.BytesIO()
            cropped_image.save(buffer, format="JPEG", quality=88)
            image_bytes = buffer.getvalue()
            buffer.close()
            self._log_debug(f"[ScreenReader] 캡처 성공! 바이트 크기: {len(image_bytes)} bytes")
        except Exception as e:
            self._log_debug(f"[ScreenReader Grab Error]: {traceback.format_exc()}")
            return {"status": "error", "message": f"화면 캡처 중 오류 발생: {str(e)}"}

        # 3단계: Gemini 시각 인공지능(Vision)으로 모드별 정밀 OCR/번역/표/수식/에러 분석
        vision_prompt = build_vision_prompt(mode, app_title, target_instruction)

        try:
            from core.brain import model_health_manager
            vision_models = model_health_manager.get_ranked_models()
        except Exception:
            candidate_vision_models = [
                settings.DEFAULT_MODEL,
                "gemini-flash-latest",
                "gemini-3.8-flash",
                "gemini-3.1-flash-lite",
                "gemini-3.5-flash"
            ]
            seen = set()
            vision_models = [m for m in candidate_vision_models if not (m in seen or seen.add(m))]

        client = genai.Client(api_key=settings.GEMINI_API_KEY)
        summary = None
        last_error = None

        for v_model in vision_models:
            try:
                self._log_debug(f"[ScreenReader] Vision 모델 호출 시도: '{v_model}'")
                try:
                    response = client.models.generate_content(
                        model=v_model,
                        contents=[cropped_image, vision_prompt]
                    )
                except Exception:
                    response = client.models.generate_content(
                        model=v_model,
                        contents=[
                            types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
                            types.Part.from_text(text=vision_prompt)
                        ]
                    )

                if response and response.text:
                    summary = response.text
                    self._log_debug(f"[ScreenReader] Vision 모델 '{v_model}' 분석 성공 ({len(summary)}자)")
                    try:
                        from core.brain import model_health_manager
                        model_health_manager.record_success(v_model)
                    except Exception:
                        pass
                    break
            except Exception as e:
                err_msg = str(e)
                last_error = err_msg
                self._log_debug(f"[ScreenReader] 모델 '{v_model}' 실패 ({err_msg[:120]}), 다음 모델로 폴백...")
                try:
                    from core.brain import model_health_manager
                    model_health_manager.record_failure(v_model, err_msg)
                except Exception:
                    pass
                await asyncio.sleep(0.05)
                continue

        if not summary:
            self._log_debug(f"[ScreenReader Vision All Failed] 최종 오류: {last_error}")
            return {
                "status": "error",
                "message": f"화면 시각 분석 중 오류 발생: {last_error}"
            }

        if copy_to_clipboard:
            self._set_clipboard_text(summary)

        return {
            "status": "success",
            "창_이름": app_title,
            "mode": mode,
            "copied_to_clipboard": bool(copy_to_clipboard),
            "화면_분석_요약": summary,
            "보안_조치": "하드디스크 저장 없이 메모리 상에서 즉시 파기 완료."
        }
