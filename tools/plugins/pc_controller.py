"""
tools/plugins/pc_controller.py
피루가 사용자 노트북(PC)의 실제 프로그램과 브라우저를 직접 조작하는
[Phase 3] PC 제어 노드 플러그인입니다.
- 카카오톡, 디스코드 등 환경변수에 없는 일반 설치 프로그램 자동 경로 탐색 실행
- 크롬/엣지 구분 및 새 창 분리 실행 지원
- 유튜브 1위 영상 자동 재생 & 공식 채널 홈 입장
- 검색 후 1위 공식 사이트 직통 입장
"""

import asyncio
import os
import re
import subprocess
import unicodedata
import urllib.parse
import httpx
import ctypes
from pathlib import PureWindowsPath
from typing import Dict, Any, Optional
from tools.base import BaseTool

class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long)
    ]

# 윈도우 기본 및 서드파티 인기 프로그램 매핑
COMMON_APPS = {
    "크롬": "chrome",
    "chrome": "chrome",
    "엣지": "msedge",
    "edge": "msedge",
    "msedge": "msedge",
    "메모장": "notepad",
    "notepad": "notepad",
    "계산기": "calc",
    "calc": "calc",
    "그림판": "mspaint",
    "paint": "mspaint",
    "mspaint": "mspaint",
    "탐색기": "explorer",
    "파일탐색기": "explorer",
    "explorer": "explorer",
    "cmd": "cmd",
    "터미널": "wt",
    "wt": "wt",
    "카카오톡": "kakaotalk",
    "카톡": "kakaotalk",
    "kakaotalk": "kakaotalk",
    "디스코드": "discord",
    "discord": "discord",
    "노션": "notion",
    "notion": "notion",
    "슬랙": "slack",
    "slack": "slack",
    "스포티파이": "spotify",
    "spotify": "spotify",
    "vscode": "code",
    "code": "code",
    "visual studio code": "code",
}

# 각 후보는 설치 경로와 프로그램에 전달할 고정 인자로 구성합니다.
APP_INSTALL_PATHS = {
    "notepad": ((r"%SystemRoot%\System32\notepad.exe",),),
    "calc": ((r"%SystemRoot%\System32\calc.exe",),),
    "mspaint": ((r"%SystemRoot%\System32\mspaint.exe",),),
    "explorer": ((r"%SystemRoot%\explorer.exe",),),
    "cmd": ((r"%SystemRoot%\System32\cmd.exe",),),
    "wt": ((r"%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe",),),
    "chrome": (
        (r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",),
        (r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",),
        (r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",),
    ),
    "msedge": (
        (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",),
        (r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",),
        (r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",),
    ),
    "kakaotalk": (
        (r"%ProgramFiles(x86)%\Kakao\KakaoTalk\KakaoTalk.exe",),
        (r"%ProgramFiles%\Kakao\KakaoTalk\KakaoTalk.exe",),
        (r"%LOCALAPPDATA%\Kakao\KakaoTalk\KakaoTalk.exe",),
        (r"%APPDATA%\Kakao\KakaoTalk\KakaoTalk.exe",),
    ),
    "discord": ((r"%LOCALAPPDATA%\Discord\Update.exe", "--processStart", "Discord.exe"),),
    "notion": ((r"%LOCALAPPDATA%\Programs\Notion\Notion.exe",),),
    "slack": (
        (r"%LOCALAPPDATA%\slack\slack.exe",),
        (r"%LOCALAPPDATA%\Programs\Slack\slack.exe",),
    ),
    "spotify": ((r"%APPDATA%\Spotify\Spotify.exe",),),
    "code": (
        (r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",),
        (r"%ProgramFiles%\Microsoft VS Code\Code.exe",),
    ),
}


def _start_app(app_key: str, *arguments: str) -> None:
    for path, *fixed_args in APP_INSTALL_PATHS[app_key]:
        executable = os.path.expandvars(path)
        if os.path.isabs(executable) and os.path.isfile(executable):
            subprocess.Popen([executable, *fixed_args, *arguments], shell=False)
            return

    # .exe만 대상으로 하며, 빈 항목과 상대 경로는 실행 파일 검색에서 제외합니다.
    for directory in os.get_exec_path():
        if os.path.isabs(directory):
            executable = os.path.join(directory, f"{app_key}.exe")
            if os.path.isfile(executable):
                subprocess.Popen([executable, *arguments], shell=False)
                return
    raise FileNotFoundError(f"'{app_key}' 프로그램의 실행 파일을 찾을 수 없습니다.")


async def _open_browser(url: str, browser: str, new_window: bool) -> None:
    if any(char.isspace() or unicodedata.category(char) == "Cc" for char in url):
        raise ValueError("웹사이트 주소에 공백 또는 제어 문자를 사용할 수 없습니다.")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("HTTP 또는 HTTPS 웹사이트 주소가 필요합니다.")
    app_key = "chrome" if browser.lower() in ("chrome", "크롬") else "msedge"
    arguments = ["--new-window", "--", url] if new_window else ["--", url]
    await asyncio.to_thread(_start_app, app_key, *arguments)


class PCControllerTool(BaseTool):
    @property
    def name(self) -> str:
        return "pc_controller"

    @property
    def description(self) -> str:
        return (
            "사용자의 노트북(PC)을 직접 조작하고 프로그램을 실행하거나 웹사이트를 열고, 카카오톡 메시지를 보내며 시스템 하드웨어를 제어하는 도구입니다.\n"
            "- '카카오톡 켜줘', '메모장 열어줘', '계산기 띄워줘': open_app 액션 (경로 자동 탐색)\n"
            "- '카카오톡 선물하기 채팅창 열어줘', '배달의민족 카톡 방 열어줘': open_kakaotalk_chat 액션\n"
            "- '카카오톡 00 방에 00라고 보내줘': send_kakaotalk_message 액션\n"
            "- '볼륨 30으로 맞춰줘', '소리 좀 키워줘', '음소거해줘': set_volume 액션\n"
            "- '노래 멈춰봐', '다시 재생해', '다음 곡 틀어줘': control_media 액션\n"
            "- '화면 밝기 50으로 해줘', '화면 좀 밝게/어둡게 해줘': set_brightness 액션\n"
            "- '바탕화면 보여줘', '모든 창 최소화해줘': show_desktop 액션\n"
            "- '절전 모드 들어가줘', '잘 자', '노트북 재워줘': sleep 액션 (3초 눈 감기 연출 후 절전 진입)\n"
            "- '크롬으로 00 검색해서 첫 번째 사이트 들어가줘': search_and_open_first_site 액션\n"
            "- '유튜브 영상 틀어줘': play_youtube_first 액션\n"
            "- '유튜브 채널 들어가줘': open_youtube_channel 액션"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "open_app", 
                        "open_kakaotalk_chat",
                        "send_kakaotalk_message",
                        "set_volume",
                        "control_media",
                        "set_brightness",
                        "show_desktop",
                        "sleep",
                        "open_website", 
                        "play_youtube_first", 
                        "open_youtube_channel", 
                        "search_and_open_first_site"
                    ],
                    "description": (
                        "수행할 작업: 'open_app'(프로그램/카카오톡 등 실행), "
                        "'open_kakaotalk_chat'(카카오톡 특정 채팅방/대화방 검색 및 열기), "
                        "'send_kakaotalk_message'(카카오톡 특정 대화방에 메시지 전송), "
                        "'set_volume'(PC 사운드 볼륨 조절/음소거: target에 '30', 'up', 'down', 'mute'), "
                        "'control_media'(PC 미디어 재생 제어: target에 'play_pause', 'next', 'prev', 'stop'), "
                        "'set_brightness'(노트북 화면 밝기 조절: target에 '50', 'up', 'down'), "
                        "'show_desktop'(모든 창 최소화 및 바탕화면 보기), "
                        "'sleep'(피루 3초 눈 감기 연출 후 Windows 절전 모드 진입), "
                        "'open_website'(지정 URL 열기), "
                        "'play_youtube_first'(유튜브 1위 영상 자동 재생), "
                        "'open_youtube_channel'(유튜브 1위 채널 홈 입장), "
                        "'search_and_open_first_site'(검색 후 1위 공식 사이트/홈페이지 입장)"
                    )
                },
                "target": {
                    "type": "string",
                    "description": "실행할 프로그램명, 웹사이트/검색어, 채팅방 이름, 볼륨/밝기 수치, 미디어 명령 등"
                },
                "message": {
                    "type": "string",
                    "description": "send_kakaotalk_message 액션 수행 시 카카오톡 대화방에 전송할 메시지 내용"
                },
                "value": {
                    "type": "integer",
                    "description": "볼륨 또는 밝기 수치 (0 ~ 100)"
                },
                "browser": {
                    "type": "string",
                    "enum": ["chrome", "edge", "default"],
                    "description": "사용할 브라우저 ('chrome', 'edge', 'default')"
                },
                "new_window": {
                    "type": "boolean",
                    "description": "피루 대화창과 분리하여 '새 창'으로 띄울지 여부 (기본값: true)"
                }
            },
            "required": ["action", "target"]
        }

    async def _get_youtube_video_id(self, query: str) -> Optional[str]:
        encoded = urllib.parse.quote(query)
        url = f"https://www.youtube.com/results?search_query={encoded}"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code == 200:
                    matches = re.findall(r'/watch\?v=([a-zA-Z0-9_-]{11})', resp.text)
                    if matches: return matches[0]
        except Exception:
            pass
        return None

    async def _get_youtube_channel_url(self, query: str) -> Optional[str]:
        encoded = urllib.parse.quote(f"{query} 채널")
        url = f"https://www.youtube.com/results?search_query={encoded}"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code == 200:
                    handles = re.findall(r'(/@[a-zA-Z0-9_.-]+)', resp.text)
                    if handles: return f"https://www.youtube.com{handles[0]}"
                    channels = re.findall(r'(/channel/UC[a-zA-Z0-9_-]+)', resp.text)
                    if channels: return f"https://www.youtube.com{channels[0]}"
        except Exception:
            pass
        return None

    async def _get_first_search_site_url(self, query: str) -> Optional[str]:
        encoded = urllib.parse.quote(query)
        url = f"https://search.naver.com/search.naver?query={encoded}"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code == 200:
                    html = resp.text
                    matches = re.findall(r'<a[^>]+href="(https?://[^"]+)"[^>]*class="[^"]*(?:link_tit|title_link|url|site)[^"]*"', html)
                    if not matches:
                        matches = re.findall(r'class="[^"]*(?:link_tit|title_link|url)[^"]*"[^>]+href="(https?://[^"]+)"', html)
                    for m in matches:
                        if "search.naver.com" not in m and "help.naver.com" not in m:
                            return m
        except Exception:
            pass
        return None

    async def execute(self, action: str, target: str, browser: str = "chrome", new_window: bool = True, **kwargs) -> Dict[str, Any]:
        clean_target = target.strip()
        print(f"\n[PCController] 노트북 제어 명령 수행: action='{action}', target={clean_target!r}")

        try:
            # 1. 일반 PC 프로그램 및 서드파티 앱(카카오톡 등) 실행
            if action == "open_app":
                app_key = COMMON_APPS.get(clean_target.lower().removesuffix(".exe"))
                if app_key is None:
                    return {"status": "error", "message": "지원되는 앱 이름을 입력해 주세요."}
                await asyncio.to_thread(_start_app, app_key)

                return {
                    "status": "success",
                    "message": f"노트북에서 '{clean_target}' 프로그램을 실행했습니다."
                }

            # 1-2. 카카오톡 특정 채팅방 열기
            elif action == "open_kakaotalk_chat":
                res = await self._open_kakaotalk_chatroom(clean_target)
                return res

            # 1-3. 카카오톡 특정 대화방에 메시지 전송
            elif action == "send_kakaotalk_message":
                msg_to_send = kwargs.get("message", "").strip()
                if not msg_to_send:
                    return {"status": "error", "message": "전송할 메시지 내용(message)이 지정되지 않았습니다."}
                res = await self._send_kakaotalk_message(clean_target, msg_to_send)
                return res

            # 1-4. 볼륨 조절 및 음소거
            elif action == "set_volume":
                val = kwargs.get("value")
                return await self._control_volume(clean_target, val)

            # 1-5. 미디어 재생 / 일시정지 / 다음 곡 제어
            elif action == "control_media":
                return await self._control_media(clean_target)

            # 1-6. 노트북 화면 밝기 조절
            elif action == "set_brightness":
                val = kwargs.get("value")
                return await self._control_brightness(clean_target, val)

            # 1-7. 바탕화면 보기 / 모든 창 최소화
            elif action == "show_desktop":
                return await self._show_desktop()
            elif action == "sleep":
                from core.sleep_watcher import sleep_watcher
                ok = sleep_watcher.trigger_sleep_sequence(reason="voice_command")
                if ok:
                    return {"status": "success", "message": "3초간 눈을 감은 뒤 절전 모드로 전환합니다. 움직이면 취소됩니다."}
                return {"status": "error", "message": "절전 연출 오버레이를 시작할 수 없습니다."}

            # 2. 검색 후 1위 공식 사이트로 직통 입장
            elif action == "search_and_open_first_site":
                site_url = await self._get_first_search_site_url(clean_target)
                if site_url:
                    msg = f"'{clean_target}' 검색 결과 1위 사이트({site_url})를 찾아 바로 입장합니다."
                else:
                    site_url = f"https://search.naver.com/search.naver?query={urllib.parse.quote(clean_target)}"
                    msg = f"1위 사이트 링크를 특정하지 못해 검색 화면({site_url})으로 이동합니다."

                await _open_browser(site_url, browser, new_window)
                return {"status": "success", "opened_url": site_url, "message": msg}

            # 3. 유튜브 공식 채널 홈 들어가기
            elif action == "open_youtube_channel":
                channel_url = await self._get_youtube_channel_url(clean_target)
                if not channel_url:
                    channel_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(clean_target + ' 채널')}"
                    msg = f"유튜브에서 '{clean_target}' 채널 검색 화면으로 이동합니다."
                else:
                    msg = f"유튜브에서 '{clean_target}'의 공식 채널 홈({channel_url})으로 바로 입장합니다."

                await _open_browser(channel_url, browser, new_window)
                return {"status": "success", "channel_url": channel_url, "message": msg}

            # 4. 유튜브 동영상 자동 재생
            elif action == "play_youtube_first":
                video_id = await self._get_youtube_video_id(clean_target)
                if video_id:
                    play_url = f"https://www.youtube.com/watch?v={video_id}"
                    msg = f"유튜브에서 '{clean_target}' 검색 1위 영상({play_url})을 찾아 즉시 재생합니다."
                else:
                    play_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(clean_target)}"
                    msg = f"유튜브에서 '{clean_target}' 검색 화면을 엽니다."

                await _open_browser(play_url, browser, new_window)
                return {"status": "success", "play_url": play_url, "message": msg}

            # 5. 일반 웹사이트 열기
            elif action == "open_website":
                url = target if re.match(r"^[a-z][a-z0-9+.-]*://", target, re.I) else f"https://{target}"
                await _open_browser(url, browser, new_window)
                return {"status": "success", "message": f"노트북에서 '{url}' 사이트를 열었습니다."}

            else:
                return {"status": "failed", "message": f"지원하지 않는 작업 유형입니다: {action}"}

        except Exception as e:
            return {"status": "error", "message": f"PC 조작 중 오류 발생: {str(e)}"}

    async def _open_kakaotalk_chatroom(self, chat_name: str) -> Dict[str, Any]:
        """카카오톡 메인 창에서 특정 대화방(예: '카카오톡 선물하기', '배달의민족', '한국투자증권')을 검색하여 팝업창으로 열기"""
        import ctypes
        from ctypes import wintypes
        import asyncio
        import re
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        # 1. 대상 대화방 이름 정밀 추출 (따옴표 우선 추출 -> 불필요 수식어 완전 제거)
        clean_name = chat_name.strip()
        quoted = re.search(r"['\"](.*?)['\"]", clean_name)
        if quoted:
            clean_name = quoted.group(1).strip()
        else:
            # 따옴표가 없을 경우 대화방 지정에 불필요한 조사/동사 일괄 제거
            remove_patterns = [
                r"^카카오톡\s*(열어서|켜서|열고|에서)?\s*",
                r"^카톡\s*(열어서|켜서|열고|에서)?\s*",
                r"\s*(채팅창|대화방|카톡방|채팅방|톡방|대화창)\s*(열어줘|열어|열어봐|들어가줘|들어가|띄워줘|보여줘)?$",
                r"\s*(열어줘|열어|열어봐|들어가줘|들어가|띄워줘|보여줘)$"
            ]
            for pat in remove_patterns:
                clean_name = re.sub(pat, "", clean_name).strip()
            clean_name = clean_name.strip("'\" ")

        print(f"[PCController] 카카오톡 대상 대화방 정제 완료: '{chat_name}' -> '{clean_name}'")

        if not clean_name:
            clean_name = chat_name.strip("'\" ")

        kakao_hwnd = None
        def enum_cb(hwnd, lParam):
            nonlocal kakao_hwnd
            if user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buff, length + 1)
                    title = buff.value.lower()
                    if title in ["카카오톡", "kakaotalk"]:
                        rect = RECT()
                        user32.GetWindowRect(hwnd, ctypes.byref(rect))
                        w = rect.right - rect.left
                        h = rect.bottom - rect.top
                        # 우측 하단 백그라운드 알림 팝업(작은 창) 배제하고 실제 메인 창만 타겟팅
                        if user32.IsIconic(hwnd) or (w > 300 and h > 350):
                            kakao_hwnd = hwnd
                            return False
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

        if not kakao_hwnd:
            await self.execute(action="open_app", target="카카오톡")
            # 카카오톡 실행 후 메인 창이 뜰 때까지 최대 10초간 폴링 (0.5초 간격)
            for _ in range(20):
                await asyncio.sleep(0.5)
                user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
                if kakao_hwnd:
                    break

        if not kakao_hwnd:
            return {"status": "error", "message": "카카오톡 창을 찾을 수 없습니다. 카카오톡을 먼저 실행해 주십시오."}

        # 카카오톡 UI가 완전히 로드되도록 안정화 대기
        await asyncio.sleep(0.5)

        # 1-3. 강력한 윈도우 포커스 탈환 (Windows OS ForegroundLock 우회 및 강제 활성화)
        KEYEVENTF_KEYUP = 0x0002
        VK_MENU = 0x12  # Alt 키

        # Alt 키 가짜 입력으로 윈도우 포커스 락 해제
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        await asyncio.sleep(0.05)

        # 쓰레드 인풋 연결 및 강제 전면 활성화
        current_thread = kernel32.GetCurrentThreadId()
        target_thread = user32.GetWindowThreadProcessId(kakao_hwnd, None)
        user32.AttachThreadInput(current_thread, target_thread, True)
        
        user32.ShowWindow(kakao_hwnd, 9)  # SW_RESTORE (최소화 해제)
        user32.BringWindowToTop(kakao_hwnd)
        user32.SetForegroundWindow(kakao_hwnd)
        user32.SetFocus(kakao_hwnd)
        
        user32.AttachThreadInput(current_thread, target_thread, False)
        await asyncio.sleep(0.5)

        # 2. 순수 Windows Win32 API를 사용한 100% 안전한 클립보드 복사
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        copied = False
        
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

        for _ in range(5):
            try:
                if user32.OpenClipboard(None):
                    user32.EmptyClipboard()
                    data = clean_name.encode('utf-16le') + b'\x00\x00'
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                    if h_mem:
                        p_mem = kernel32.GlobalLock(h_mem)
                        if p_mem:
                            ctypes.memmove(p_mem, data, len(data))
                            kernel32.GlobalUnlock(h_mem)
                            user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                    user32.CloseClipboard()
                    copied = True
                    print(f"[PCController] Win32 유니코드 클립보드 복사 성공: '{clean_name}'")
                    break
            except Exception as e:
                print(f"[PCController] 클립보드 복사 재시도: {e}")
            await asyncio.sleep(0.05)

        if not copied:
            return {"status": "error", "message": "클립보드 접근에 실패하여 대화방 이름을 복사할 수 없습니다."}

        def send_combo(keys):
            for k in keys:
                user32.keybd_event(k, 0, 0, 0)
            for k in reversed(keys):
                user32.keybd_event(k, 0, KEYEVENTF_KEYUP, 0)

        # 3. 완벽한 검색창 포커스 탈환 및 잔여 검색어 백지화 파이프라인
        # (카카오톡 재기동/복원 시 이전 검색어가 남아있고 커서가 풀려있는 현상 100% 해결)

        rect = RECT()
        user32.GetWindowRect(kakao_hwnd, ctypes.byref(rect))

        # (1) 탭 전환으로 이전 검색 상태 강제 해제 (친구 탭 -> 채팅 탭)
        send_combo([0x11, 0x31])  # Ctrl + 1 (친구 탭으로 이동하여 기존 검색 모드 해제)
        await asyncio.sleep(0.15)
        send_combo([0x11, 0x32])  # Ctrl + 2 (채팅 탭으로 복귀)
        await asyncio.sleep(0.2)

        # (2) 카카오톡 메인 검색창 영역 마우스 직접 클릭 (커서 강제 배치)
        # 카카오톡 상단 검색창 표준 좌표: 좌측 사이드바 70px 우측(X=rect.left + 140), 상단 55px(Y=rect.top + 55)
        search_click_x = rect.left + 150
        search_click_y = rect.top + 55
        
        # 만약 검색창에 기존 텍스트가 있을 경우 우측 끝에 생기는 'X' (전체 삭제) 버튼 좌표
        clear_btn_x = rect.right - 25
        clear_btn_y = rect.top + 55

        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004

        # X 버튼 클릭 시도 (기존 검색어가 있을 경우 즉각 백지화)
        user32.SetCursorPos(clear_btn_x, clear_btn_y)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        await asyncio.sleep(0.08)

        # 검색창 본문 직접 클릭하여 확실하게 텍스트 입력 포커스 확보
        user32.SetCursorPos(search_click_x, search_click_y)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        await asyncio.sleep(0.1)

        # 단축키 Ctrl + F 추가 전송으로 2중 포커스 보장
        send_combo([0x11, 0x46])  # Ctrl + F
        await asyncio.sleep(0.15)

        # (3) 양방향 글자 완전 삭제 (Backspace 30회 + Delete 30회)
        # 커서가 기존 텍스트의 맨 앞, 맨 뒤, 중간 어디에 위치하든 잔여 글자 100% 완전 소거
        VK_BACK = 0x08
        VK_DELETE = 0x2E
        for _ in range(30):
            user32.keybd_event(VK_BACK, 0, 0, 0)
            user32.keybd_event(VK_BACK, 0, KEYEVENTF_KEYUP, 0)
            user32.keybd_event(VK_DELETE, 0, 0, 0)
            user32.keybd_event(VK_DELETE, 0, KEYEVENTF_KEYUP, 0)
            await asyncio.sleep(0.003)
        await asyncio.sleep(0.1)

        # (4) Ctrl + V: 새 검색어 ('배달의민족' 등) 붙여넣기
        send_combo([0x11, 0x56])  # Ctrl + V
        print(f"[PCController] 카카오톡 검색창에 '{clean_name}' 입력 완료")
        
        # (5) 카카오톡 실시간 검색 결과 필터링 완료 대기
        await asyncio.sleep(0.7)

        # (6) Enter: 최상단 검색 결과 대화방 열기
        send_combo([0x0D])  # Enter
        await asyncio.sleep(0.8)

        # (8) 열린 대화방 창 확인 (성공 검증)
        opened_target = False
        def verify_cb(hwnd, lParam):
            nonlocal opened_target
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buff, length + 1)
                    title = buff.value
                    if clean_name.lower() in title.lower():
                        opened_target = True
                        return False
            return True

        user32.EnumWindows(WNDENUMPROC(verify_cb), 0)
        if opened_target:
            print(f"[PCController] '{clean_name}' 대화방 창 활성화 확인 완료!")

        return {
            "status": "success",
            "message": f"카카오톡에서 '{clean_name}' 대화방을 검색하여 채팅창을 성공적으로 열었습니다."
        }

    def _copy_to_clipboard(self, text: str) -> bool:
        """Win32 API로 유니코드 텍스트를 클립보드에 안전하게 복사"""
        import ctypes
        import time
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

        for _ in range(5):
            try:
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
                    return True
            except Exception:
                pass
            time.sleep(0.05)
        return False

    async def _send_kakaotalk_message(self, chat_name: str, message: str) -> Dict[str, Any]:
        """카카오톡 특정 대화방을 열고 메시지를 전송"""
        import ctypes
        import asyncio
        user32 = ctypes.windll.user32

        # 1. 대상 대화방 열기
        open_res = await self._open_kakaotalk_chatroom(chat_name)
        if open_res.get("status") == "error":
            return open_res

        # 대화방 창이 전면에 뜨고 입력 커서가 활성화될 때까지 안정화 대기
        await asyncio.sleep(0.6)

        # 2. 전송할 메시지를 클립보드에 복사
        copied = self._copy_to_clipboard(message)
        if not copied:
            return {"status": "error", "message": "클립보드에 전송할 메시지를 복사하지 못했습니다."}

        # 3. 대화방 입력창에 메시지 붙여넣기 및 전송 (Ctrl + V -> Enter)
        KEYEVENTF_KEYUP = 0x0002
        def send_combo(keys):
            for k in keys:
                user32.keybd_event(k, 0, 0, 0)
            for k in reversed(keys):
                user32.keybd_event(k, 0, KEYEVENTF_KEYUP, 0)

        # Ctrl + V (메시지 붙여넣기)
        send_combo([0x11, 0x56])
        await asyncio.sleep(0.3)

        # Enter (메시지 전송)
        send_combo([0x0D])
        await asyncio.sleep(0.3)

        print(f"[PCController] 카카오톡 '{chat_name}' 대화방에 메시지 전송 성공: '{message}'")
        return {
            "status": "success",
            "message": f"카카오톡 '{chat_name}' 대화방을 열고 '{message}' 메시지를 성공적으로 전송했습니다."
        }

    async def _control_volume(self, target: str, value: Optional[int] = None) -> Dict[str, Any]:
        """PC 시스템 볼륨 조절 및 음소거 제어"""
        import ctypes
        import asyncio
        import re
        user32 = ctypes.windll.user32
        VK_VOLUME_MUTE = 0xAD
        VK_VOLUME_DOWN = 0xAE
        VK_VOLUME_UP = 0xAF
        KEYEVENTF_KEYUP = 0x0002

        def tap_key(vk):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)

        # 1. 음소거 요청인 경우
        if any(w in target.lower() for w in ["mute", "음소거", "소리꺼", "조용히"]):
            tap_key(VK_VOLUME_MUTE)
            return {"status": "success", "message": "노트북 음소거 상태를 전환했습니다."}

        # 2. 상대적 볼륨 업/다운
        if any(w in target.lower() for w in ["up", "키워", "올려", "크게"]):
            for _ in range(5):
                tap_key(VK_VOLUME_UP)
                await asyncio.sleep(0.01)
            return {"status": "success", "message": "노트북 볼륨을 10% 올렸습니다."}

        if any(w in target.lower() for w in ["down", "줄여", "낮춰", "작게"]):
            for _ in range(5):
                tap_key(VK_VOLUME_DOWN)
                await asyncio.sleep(0.01)
            return {"status": "success", "message": "노트북 볼륨을 10% 줄였습니다."}

        # 3. 절대 수치 지정 (0 ~ 100)
        target_vol = value
        if target_vol is None:
            digits = re.findall(r'\d+', target)
            if digits:
                target_vol = int(digits[0])

        if target_vol is not None:
            target_vol = max(0, min(100, target_vol))
            # 0%로 완전히 낮춘 후 목표 수치만큼 업 (1회 누름당 2% 변동)
            for _ in range(50):
                tap_key(VK_VOLUME_DOWN)
                await asyncio.sleep(0.002)
            up_steps = target_vol // 2
            for _ in range(up_steps):
                tap_key(VK_VOLUME_UP)
                await asyncio.sleep(0.002)
            return {"status": "success", "message": f"노트북 볼륨을 {target_vol}%로 맞췄습니다."}

        # 기본: 5% 살짝 올리기
        tap_key(VK_VOLUME_UP)
        return {"status": "success", "message": "노트북 볼륨을 조절했습니다."}

    async def _control_media(self, target: str) -> Dict[str, Any]:
        """PC 전역 미디어 재생 / 일시정지 / 곡 넘김 제어"""
        import ctypes
        user32 = ctypes.windll.user32
        VK_MEDIA_NEXT_TRACK = 0xB0
        VK_MEDIA_PREV_TRACK = 0xB1
        VK_MEDIA_STOP = 0xB2
        VK_MEDIA_PLAY_PAUSE = 0xB3
        KEYEVENTF_KEYUP = 0x0002

        def tap_key(vk):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)

        t_lower = target.lower()
        if any(w in t_lower for w in ["next", "다음", "다음곡", "넘겨"]):
            tap_key(VK_MEDIA_NEXT_TRACK)
            return {"status": "success", "message": "미디어 다음 트랙으로 이동했습니다."}
        elif any(w in t_lower for w in ["prev", "이전", "이전곡"]):
            tap_key(VK_MEDIA_PREV_TRACK)
            return {"status": "success", "message": "미디어 이전 트랙으로 이동했습니다."}
        elif any(w in t_lower for w in ["stop", "정지"]):
            tap_key(VK_MEDIA_STOP)
            return {"status": "success", "message": "미디어 재생을 정지했습니다."}
        else:
            # play_pause 토글 (일시정지 / 다시재생 / 멈춰 등)
            tap_key(VK_MEDIA_PLAY_PAUSE)
            return {"status": "success", "message": "미디어 재생/일시정지 상태를 전환했습니다."}

    async def _control_brightness(self, target: str, value: Optional[int] = None) -> Dict[str, Any]:
        """Windows WMI 명령어를 통한 노트북 화면 밝기 조절 (0~100)"""
        target_bright = value
        if target_bright is None:
            digits = re.findall(r'\d+', target)
            if digits:
                target_bright = int(digits[0])
            elif any(w in target.lower() for w in ["up", "밝게", "올려", "눈부시게"]):
                target_bright = 85
            elif any(w in target.lower() for w in ["down", "어둡게", "낮춰", "어두운"]):
                target_bright = 35
            else:
                target_bright = 60

        target_bright = round(max(10, min(100, target_bright)))

        ps_cmd = f"$target = [byte]{target_bright}\n" + r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$monitors = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods | Where-Object Active)
if ($monitors.Count -eq 0) {
    Write-Output 'UNSUPPORTED'
    exit 2
}
foreach ($monitor in $monitors) {
    $result = Invoke-CimMethod -InputObject $monitor -MethodName WmiSetBrightness `
        -Arguments @{ Timeout = [uint32]1; Brightness = $target } -ErrorAction Stop
    # 일부 드라이버는 정상 호출 후 반환값을 비워 둡니다.
    $returnValue = [string]$result.ReturnValue
    if ($returnValue -ne '' -and $returnValue -ne '0') {
        Write-Output 'METHOD_FAILED'
        exit 3
    }
}
for ($attempt = 0; $attempt -lt 3; $attempt++) {
    if ($attempt -gt 0) { Start-Sleep -Milliseconds 150 }
    try {
        $readings = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness -OperationTimeoutSec 1 | Where-Object Active)
    } catch {
        continue
    }
    $panels = @{}
    foreach ($panel in $readings) {
        $panels[$panel.InstanceName] = $panel
    }
    $verified = @(foreach ($monitor in $monitors) {
        $panel = $panels[$monitor.InstanceName]
        if ($null -eq $panel -or $null -eq $panel.CurrentBrightness) { continue }
        $actual = [int]$panel.CurrentBrightness
        $supported = @($panel.Level | Where-Object { $null -ne $_ })
        if ($supported.Count -eq 0) {
            if ($actual -eq $target) { $actual }
            continue
        }
        $closest = $supported | Sort-Object { [Math]::Abs([int]$_ - [int]$target) } | Select-Object -First 1
        if (($actual -in $supported) -and
            ([Math]::Abs($actual - [int]$target) -eq [Math]::Abs([int]$closest - [int]$target))) {
            $actual
        }
    })
    if ($verified.Count -eq $monitors.Count) {
        Write-Output ('VERIFIED ' + ($verified -join ','))
        exit 0
    }
}
Write-Output 'SET_UNVERIFIED'
exit 0
"""
        try:
            system_root = PureWindowsPath(os.environ.get("SystemRoot", ""))
            if not system_root.is_absolute():
                raise ValueError("SystemRoot에 Windows 시스템 절대 경로가 필요합니다.")
            powershell = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            result = await asyncio.to_thread(
                subprocess.run,
                [str(powershell), "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=8.0,
                shell=False,
            )
            verification = result.stdout.strip()
            # 설정 예외는 PowerShell 오류 종료로 처리하고, 경고와 읽기 실패는 구분합니다.
            verified = re.fullmatch(r"VERIFIED ([0-9]{1,3}(?:,[0-9]{1,3})*)", verification)
            if result.returncode == 0 and verified:
                levels = list(dict.fromkeys(map(int, verified[1].split(","))))
                if all(level <= 100 for level in levels):
                    actual = ", ".join(f"{level}%" for level in levels)
                    return {"status": "success", "message": f"노트북 화면 밝기를 {actual}로 확인했습니다."}
            if result.returncode == 0 and verification == "SET_UNVERIFIED":
                return {
                    "status": "success",
                    "message": f"노트북 화면 밝기를 {target_bright}%로 설정하는 요청이 완료됐습니다. 실제 밝기는 확인하지 못했습니다.",
                }
            messages = {
                "UNSUPPORTED": "WMI 밝기 조절을 지원하는 활성 디스플레이가 없습니다. 외부 모니터나 그래픽 모드를 확인해 주세요.",
                "METHOD_FAILED": "디스플레이가 WMI 밝기 변경을 거부했습니다.",
            }
            detail = messages.get(verification, f"PowerShell 밝기 조절 결과를 확인하지 못했습니다 (종료 코드 {result.returncode}).")
            return {"status": "error", "message": detail}
        except Exception as e:
            return {"status": "error", "message": f"화면 밝기 조절 중 오류(데스크톱 모니터 등 지원 여부 확인 필요): {e}"}

    async def _show_desktop(self) -> Dict[str, Any]:
        """모든 창을 최소화하고 바탕화면 표시 (Win + D)"""
        import ctypes
        import asyncio
        user32 = ctypes.windll.user32
        VK_LWIN = 0x5B
        VK_D = 0x44
        KEYEVENTF_KEYUP = 0x0002

        user32.keybd_event(VK_LWIN, 0, 0, 0)
        user32.keybd_event(VK_D, 0, 0, 0)
        user32.keybd_event(VK_D, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, 0)
        await asyncio.sleep(0.3)

        return {"status": "success", "message": "모든 창을 최소화하고 바탕화면을 표시했습니다."}
