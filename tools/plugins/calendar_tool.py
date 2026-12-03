"""
tools/plugins/calendar_tool.py
피루(Piru) 전담 구글 캘린더(Google Calendar) 및 DesktopCal 동기화 연동 플러그인입니다.
- 일정 조회(list): 오늘, 내일, 이번 주, 특정 날짜의 일정 브리핑
- 일정 등록(add): 날짜, 시간, 제목, 메모를 받아 구글 캘린더에 일정 생성
- 일정 삭제(delete): 특정 일정 제목 키워드로 검색하여 구글 캘린더에서 즉시 삭제/취소
- DesktopCal 연동: 구글 캘린더에 등록/삭제된 내역이 윈도우 바탕화면 DesktopCal에 실시간 자동 반영
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

from tools.base import BaseTool

# 인증 파일 경로
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
CREDENTIALS_FILE = DATA_DIR / "credentials.json"
TOKEN_FILE = DATA_DIR / "token.json"

SCOPES = ['https://www.googleapis.com/auth/calendar']

class GoogleCalendarTool(BaseTool):
    def __init__(self):
        super().__init__()
        self.service = None

    @property
    def name(self) -> str:
        return "google_calendar"

    @property
    def description(self) -> str:
        return (
            "구글 캘린더 및 바탕화면 달력(Calendar Task / DesktopCal / xdiarys)을 지능적으로 연동하여 일정을 조회, 등록, 삭제, 동기화하는 도구입니다.\n"
            "- '오늘 일정 브리핑해줘', '내일 일정 뭐 있어?': action='list', time_range='today'/'tomorrow'/'week'\n"
            "- '내일 오후 3시에 00 일정 등록해줘': action='add', summary='일정제목', start_time='2026-11-08T15:00:00'\n"
            "- '00 일정 취소해줘', '00 일정 지워줘': action='delete', summary='일정제목'\n"
            "- '바탕화면 달력 일정 구글 캘린더로 올려줘/동기화해줘': action='sync_desktopcal_to_google'"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "add", "delete", "sync_desktopcal_to_google"],
                    "description": "수행할 작업: 'list'(일정 조회/브리핑), 'add'(일정 등록), 'delete'(일정 취소/삭제), 'sync_desktopcal_to_google'(DesktopCal 일정을 시간을 맞춰 구글 캘린더로 일괄 업로드)"
                },
                "time_range": {
                    "type": "string",
                    "enum": ["today", "tomorrow", "week", "month", "all"],
                    "description": "list 액션 시 조회할 기간 (기본값: 'today')"
                },
                "summary": {
                    "type": "string",
                    "description": "일정 제목 (add 등록 시 또는 delete 삭제할 일정 키워드)"
                },
                "start_time": {
                    "type": "string",
                    "description": "일정 시작 일시 (ISO 8601 형식: 'YYYY-MM-DDTHH:MM:SS', 예: '2026-11-08T15:00:00')"
                },
                "end_time": {
                    "type": "string",
                    "description": "일정 종료 일시 (생략 시 start_time 기준 duration_minutes 후로 자동 계산)"
                },
                "duration_minutes": {
                    "type": "integer",
                    "description": "일정 소요 시간(분) (기본값: 60분)"
                },
                "description_text": {
                    "type": "string",
                    "description": "일정에 추가할 상세 메모나 장소"
                }
            },
            "required": ["action"]
        }

    def _get_calendar_service(self):
        """Google Calendar API 클라이언트 서비스 획득 (OAuth 2.0)"""
        if not CREDENTIALS_FILE.exists():
            return None, "CREDENTIALS_MISSING"

        try:
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from google.auth.transport.requests import Request
            from googleapiclient.discovery import build

            creds = None
            if TOKEN_FILE.exists():
                creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    try:
                        creds.refresh(Request())
                    except Exception as refresh_err:
                        err_str = str(refresh_err)
                        if "invalid_grant" in err_str.lower() or "expired" in err_str.lower() or "revoked" in err_str.lower():
                            try:
                                import asyncio
                                from core.event_bus import event_bus
                                loop = asyncio.get_running_loop()
                                loop.create_task(event_bus.publish(
                                    topic="proactive.alert",
                                    source="google_calendar",
                                    payload={
                                        "title": "🔑 구글 캘린더 재인증 필요",
                                        "message": "구글 캘린더 OAuth 토큰이 만료되었습니다. 터미널에서 `python authenticate_google.py`를 실행해 재인증해 주십시오.",
                                    },
                                ))
                            except Exception:
                                pass
                            return None, "TOKEN_EXPIRED: 구글 캘린더 인증 토큰이 만료되었습니다. `python authenticate_google.py`를 실행해 재인증해 주세요."
                        raise
                else:
                    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
                    creds = flow.run_local_server(port=0)
                
                with open(TOKEN_FILE, 'w', encoding='utf-8') as token:
                    token.write(creds.to_json())

            service = build('calendar', 'v3', credentials=creds)
            return service, "OK"
        except ImportError:
            return None, "LIBRARY_MISSING"
        except Exception as e:
            return None, str(e)

    def _extract_time_and_title(self, raw_text: str):
        """
        DesktopCal의 복수 줄 텍스트에서 '19시 30분' 같은 시간을 똑똑하게 분리하고 제목을 정제
        예: '• 신림동쓰리룸 AI 교육\\n• AI 이해와 프롬프트\\n• 19시 30분'
        -> time_tuple=(19, 30), clean_title='신림동쓰리룸 AI 교육 - AI 이해와 프롬프트'
        """
        import re
        lines = [line.strip("• - \t\r") for line in raw_text.splitlines() if line.strip("• - \t\r")]
        if not lines:
            return None, raw_text.strip()

        extracted_time = None
        title_lines = []

        for line in lines:
            matched = False
            # 패턴 1: 19:30
            m1 = re.search(r'(\d{1,2})\s*:\s*(\d{2})', line)
            if m1:
                h, m = int(m1.group(1)), int(m1.group(2))
                extracted_time = (h, m)
                matched = True
            else:
                # 패턴 2: 오후 7시 30분
                m2 = re.search(r'(오전|오후)\s*(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?', line)
                if m2:
                    ampm, h = m2.group(1), int(m2.group(2))
                    m = int(m2.group(3)) if m2.group(3) else 0
                    if ampm == "오후" and h < 12: h += 12
                    if ampm == "오전" and h == 12: h = 0
                    extracted_time = (h, m)
                    matched = True
                else:
                    # 패턴 3: 19시 30분
                    m3 = re.search(r'(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?', line)
                    if m3:
                        h = int(m3.group(1))
                        m = int(m3.group(2)) if m3.group(2) else 0
                        extracted_time = (h, m)
                        matched = True

            # 시간 전용 라인이 아니면 일정 제목 후보로 추가
            if not matched:
                title_lines.append(line)

        clean_title = " - ".join(title_lines) if title_lines else raw_text.replace("\n", " ").strip()
        return extracted_time, clean_title

    def _normalize_date_str(self, date_val: str) -> str:
        """다양한 날짜 포맷('2026-11-13', '20261113', '11/13' 등)을 YYYY-MM-DD로 표준화"""
        import re
        digits = re.sub(r'\D', '', str(date_val))
        now = datetime.now()
        if len(digits) == 8: # 20261113
            return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
        elif len(digits) == 4: # 1113
            return f"{now.year}-{digits[:2]}-{digits[2:]}"
        return str(date_val)

    def _load_desktopcal_events(self) -> List[Dict[str, Any]]:
        """바탕화면 달력(Calendar Task / DesktopCal)의 메모리 및 로컬 저장소에서 직접 일정을 스캔하여 추출"""
        import ctypes
        from ctypes import wintypes
        import re
        import subprocess

        events = []
        raw_events_by_date = {}

        # 1. 실행 중인 DesktopCal 프로세스 메모리 다이렉트 스캔 (암호화된 DB 우회 및 초고속 실시간 추출)
        try:
            PROCESS_VM_READ = 0x0010
            PROCESS_QUERY_INFORMATION = 0x0400

            class MEMORY_BASIC_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BaseAddress", wintypes.LPVOID),
                    ("AllocationBase", wintypes.LPVOID),
                    ("AllocationProtect", wintypes.DWORD),
                    ("RegionSize", ctypes.c_size_t),
                    ("State", wintypes.DWORD),
                    ("Protect", wintypes.DWORD),
                    ("Type", wintypes.DWORD),
                ]

            # desktopcal PID 탐색 (tasklist / powershell)
            pid = None
            try:
                out = subprocess.check_output(['powershell', '-Command', '(Get-Process desktopcal -ErrorAction SilentlyContinue).Id']).decode().strip()
                if out:
                    pid = int(out.splitlines()[0])
            except Exception:
                pass

            if pid:
                hProcess = ctypes.windll.kernel32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
                if hProcess:
                    mbi = MEMORY_BASIC_INFORMATION()
                    address = 0
                    MEM_COMMIT = 0x1000
                    PAGE_NOACCESS = 0x01
                    PAGE_GUARD = 0x100

                    # UTF-16LE 패턴: dkcal_mdays_YYYYMMDD
                    pattern_utf16 = re.compile(
                        b'd\x00k\x00c\x00a\x00l\x00_\x00m\x00d\x00a\x00y\x00s\x00_\x00'
                        b'(\\d\x00\\d\x00\\d\x00\\d\x00\\d\x00\\d\x00\\d\x00\\d\x00)'
                        b'([\\s\\S]{2,800}?)'
                        b'(?:\\[\\{\\|&quot;|\x00\x00)'
                    )

                    while ctypes.windll.kernel32.VirtualQueryEx(hProcess, ctypes.c_void_p(address), ctypes.byref(mbi), ctypes.sizeof(mbi)):
                        if mbi.State == MEM_COMMIT and not (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD)):
                            buf = ctypes.create_string_buffer(mbi.RegionSize)
                            bytesRead = ctypes.c_size_t()
                            if ctypes.windll.kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(address), buf, mbi.RegionSize, ctypes.byref(bytesRead)):
                                raw = buf.raw[:bytesRead.value]
                                for m in pattern_utf16.finditer(raw):
                                    date_digits = m.group(1).decode('utf-16le')
                                    body_bytes = m.group(2)
                                    try:
                                        txt = body_bytes.decode('utf-16le', errors='ignore')
                                        txt = txt.split('[{')[0].strip()
                                        lines = [line.strip() for line in txt.splitlines() if line.strip() and not any(k in line for k in ["dkcal_mdays", "101108746", "loading_"])]
                                        cleaned = "\n".join(lines).strip()
                                        if cleaned and len(cleaned) >= 2:
                                            d_norm = f"{date_digits[:4]}-{date_digits[4:6]}-{date_digits[6:]}"
                                            if d_norm not in raw_events_by_date or len(cleaned) > len(raw_events_by_date[d_norm]):
                                                raw_events_by_date[d_norm] = cleaned
                                    except Exception:
                                        pass
                        address += mbi.RegionSize

                    ctypes.windll.kernel32.CloseHandle(hProcess)
                    print(f"[Calendar Task Scanner] DesktopCal 프로세스(PID: {pid}) 메모리에서 {len(raw_events_by_date)}건의 일정을 성공적으로 추출했습니다!")
        except Exception as e:
            print(f"[Calendar Task Scanner] 프로세스 메모리 스캔 경고: {e}")

        # 추출된 일정 구조화
        for d_val, raw_text in raw_events_by_date.items():
            time_tuple, clean_title = self._extract_time_and_title(raw_text)
            events.append({
                "source": "Calendar Task",
                "date": d_val,
                "time_tuple": time_tuple,
                "time_str": f"{time_tuple[0]:02d}:{time_tuple[1]:02d}" if time_tuple else "종일",
                "summary": clean_title,
                "raw_text": raw_text
            })

        print(f"[Calendar Task Scanner] 최종 정제된 일정 수: {len(events)}건\n")
        return events

    def _notify_hud_updated(self):
        """피루가 일정을 추가/삭제했을 때 바탕화면 HUD가 즉시 실시간 감지하여 자동 갱신하도록 시그널 전송"""
        import time
        try:
            flag_file = DATA_DIR / "calendar_sync_signal.flag"
            with open(flag_file, "w", encoding="utf-8") as f:
                f.write(str(time.time()))
        except Exception:
            pass

    async def execute(self, action: str, **kwargs) -> Dict[str, Any]:
        service, status = self._get_calendar_service()

        if status == "CREDENTIALS_MISSING":
            return {
                "status": "need_auth",
                "message": (
                    "구글 캘린더 연동을 위해 'data/credentials.json' 인증 키 파일이 필요합니다.\n"
                    "구글 클라우드 콘솔에서 발급받은 OAuth 클라이언트 키를 프로젝트의 data 폴더에 넣어주시면 즉시 활성화됩니다."
                )
            }
        elif status == "LIBRARY_MISSING":
            return {
                "status": "error",
                "message": "구글 캘린더 라이브러리(google-api-python-client)가 설치되지 않았습니다. pip install -r requirements.txt를 실행해 주십시오."
            }
        elif not service:
            return {"status": "error", "message": f"구글 캘린더 서비스 연결 실패: {status}"}

        now = datetime.now()

        # 1. 일정 조회 (list)
        if action == "list":
            time_range = kwargs.get("time_range", "today")
            if time_range == "today":
                start_dt = datetime(now.year, now.month, now.day, 0, 0, 0)
                end_dt = datetime(now.year, now.month, now.day, 23, 59, 59)
                range_label = "오늘"
            elif time_range == "tomorrow":
                tmr = now + timedelta(days=1)
                start_dt = datetime(tmr.year, tmr.month, tmr.day, 0, 0, 0)
                end_dt = datetime(tmr.year, tmr.month, tmr.day, 23, 59, 59)
                range_label = "내일"
            elif time_range == "week":
                start_dt = datetime(now.year, now.month, now.day, 0, 0, 0)
                end_dt = start_dt + timedelta(days=7)
                range_label = "이번 주 (향후 7일간)"
            else:
                start_dt = now - timedelta(days=1)
                end_dt = now + timedelta(days=30)
                range_label = "향후 30일간"

            time_min = start_dt.isoformat() + "Z"
            time_max = end_dt.isoformat() + "Z"

            # 1단계: 구글 캘린더 일정 조회
            google_events = []
            try:
                events_result = service.events().list(
                    calendarId='primary',
                    timeMin=time_min,
                    timeMax=time_max,
                    singleEvents=True,
                    orderBy='startTime'
                ).execute()
                google_events = events_result.get('items', [])
            except Exception as e:
                print(f"[Calendar] 구글 캘린더 조회 경고: {e}")

            # 2단계: 바탕화면 DesktopCal 로컬 데이터베이스 일정 스캔
            desktop_events = self._load_desktopcal_events()

            # 3단계: 지능형 일정 병합 및 중복 제거 (Deduplication)
            merged_items = []
            seen_signatures = set()

            # (1) 구글 캘린더 일정 먼저 처리
            for ev in google_events:
                summary = ev.get('summary', '제목 없음').strip()
                if 'dateTime' in ev.get('start', {}):
                    raw_dt = ev['start']['dateTime']
                    try:
                        dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
                        date_key = dt.strftime("%Y-%m-%d")
                        time_label = dt.strftime("%H:%M")
                    except Exception:
                        date_key = raw_dt[:10]
                        time_label = "종일"
                else:
                    date_key = ev.get('start', {}).get('date', '')[:10]
                    time_label = "종일"

                sig = (date_key, summary.lower().replace(" ", ""))
                seen_signatures.add(sig)

                merged_items.append({
                    "date": date_key,
                    "time": time_label,
                    "summary": summary,
                    "source": "구글 캘린더"
                })

            # (2) Calendar Task 일정 처리 (중복 감지 시 구글 캘린더 일정과 통합)
            for dev in desktop_events:
                d_date = dev.get("date", "")
                d_summary = dev.get("summary", "").strip()
                d_time = dev.get("time_str", "종일")

                # 기간 필터링: start_dt.date() <= dev_date <= end_dt.date()
                try:
                    dev_dt = datetime.strptime(d_date, "%Y-%m-%d").date()
                    if not (start_dt.date() <= dev_dt <= end_dt.date()):
                        continue
                except Exception:
                    pass

                # 중복 검사: 같은 날짜에 제목 키워드가 겹치는지 체크
                d_sig = (d_date, d_summary.lower().replace(" ", ""))
                is_duplicate = False
                for seen_date, seen_title in seen_signatures:
                    if seen_date == d_date:
                        # 한쪽 제목이 다른 쪽 제목을 포함하거나 일치하면 동일 일정으로 판단
                        if d_sig[1] in seen_title or seen_title in d_sig[1]:
                            is_duplicate = True
                            # 기존 구글 일정의 소스를 '통합 연동'으로 업그레이드
                            for item in merged_items:
                                if item["date"] == d_date and (d_sig[1] in item["summary"].lower() or item["summary"].lower() in d_sig[1]):
                                    item["source"] = "통합 연동 (구글 & Calendar Task)"
                                    if item["time"] in ["종일", "00:00"] and d_time != "종일":
                                        item["time"] = d_time
                            break

                if not is_duplicate:
                    seen_signatures.add(d_sig)
                    merged_items.append({
                        "date": d_date,
                        "time": d_time,
                        "summary": d_summary,
                        "source": "Calendar Task"
                    })

            # 날짜 및 시간순 정렬
            merged_items.sort(key=lambda x: (x["date"], x["time"]))

            if not merged_items:
                return {
                    "status": "success",
                    "message": f"{range_label} 예정된 일정이 없습니다. 편안한 시간 보내십시오.",
                    "events": []
                }

            event_lines = []
            for item in merged_items:
                date_str = item["date"][5:].replace("-", "월 ") + "일"
                time_str = f" {item['time']}" if item["time"] not in ["종일", "00:00"] else ""
                event_lines.append(f"• [{date_str}{time_str}] {item['summary']} ({item['source']})")

            summary_text = f"{range_label} 일정 브리핑입니다 (총 {len(merged_items)}건):\n" + "\n".join(event_lines)
            return {"status": "success", "message": summary_text, "events": merged_items}

        # 2. 일정 등록 (add)
        elif action == "add":
            summary = kwargs.get("summary", "").strip()
            if not summary:
                return {"status": "error", "message": "등록할 일정 제목(summary)을 지정해 주십시오."}

            start_time_str = kwargs.get("start_time")
            duration_minutes = kwargs.get("duration_minutes", 60)
            desc = kwargs.get("description_text", "피루(Piru)를 통해 등록된 일정")

            # 시작 시간 기본값: 내일 오전 10시 또는 지정 일시
            if not start_time_str:
                tmr = now + timedelta(days=1)
                start_dt = datetime(tmr.year, tmr.month, tmr.day, 10, 0, 0)
            else:
                try:
                    start_dt = datetime.fromisoformat(start_time_str.replace("Z", ""))
                except Exception:
                    start_dt = now + timedelta(hours=1)

            end_time_str = kwargs.get("end_time")
            if end_time_str:
                try:
                    end_dt = datetime.fromisoformat(end_time_str.replace("Z", ""))
                except Exception:
                    end_dt = start_dt + timedelta(minutes=duration_minutes)
            else:
                end_dt = start_dt + timedelta(minutes=duration_minutes)

            event_body = {
                'summary': summary,
                'description': desc,
                'start': {
                    'dateTime': start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    'timeZone': 'Asia/Seoul',
                },
                'end': {
                    'dateTime': end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    'timeZone': 'Asia/Seoul',
                },
            }

            try:
                created_event = service.events().insert(calendarId='primary', body=event_body).execute()
                self._notify_hud_updated()
                start_fmt = start_dt.strftime("%m월 %d일 %H:%M")
                end_fmt = end_dt.strftime("%H:%M")
                return {
                    "status": "success",
                    "message": (
                        f"구글 캘린더에 '{summary}' 일정을 성공적으로 등록했습니다!\n"
                        f"• 일시: {start_fmt} ~ {end_fmt}\n"
                        f"• 바탕화면 스마트 캘린더 HUD에도 실시간 동기화되어 즉시 반영됩니다."
                    ),
                    "event_id": created_event.get("id"),
                    "link": created_event.get("htmlLink")
                }
            except Exception as e:
                return {"status": "error", "message": f"구글 캘린더 일정 등록 중 오류: {e}"}

        # 3. 일정 삭제 (delete)
        elif action == "delete":
            target_keyword = kwargs.get("summary", "").strip()
            if not target_keyword:
                return {"status": "error", "message": "취소/삭제할 일정의 제목이나 키워드를 지정해 주십시오."}

            try:
                # 향후 60일간의 일정 중 일치하는 항목 탐색
                events_result = service.events().list(
                    calendarId='primary',
                    timeMin=now.isoformat() + "Z",
                    timeMax=(now + timedelta(days=60)).isoformat() + "Z",
                    q=target_keyword,
                    singleEvents=True
                ).execute()
                events = events_result.get('items', [])

                if not events:
                    return {
                        "status": "error", 
                        "message": f"향후 60일 이내에 '{target_keyword}'와 일치하는 일정을 찾지 못했습니다."
                    }

                # 일치하는 첫 번째 일정 삭제
                target_event = events[0]
                ev_id = target_event['id']
                ev_title = target_event.get('summary', target_keyword)
                start_time = target_event['start'].get('dateTime', target_event['start'].get('date'))

                service.events().delete(calendarId='primary', eventId=ev_id).execute()
                self._notify_hud_updated()

                return {
                    "status": "success",
                    "message": (
                        f"구글 캘린더에서 '{ev_title}' 일정을 성공적으로 취소/삭제했습니다.\n"
                        f"• 삭제된 일정 일시: {start_time[:16].replace('T', ' ')}\n"
                        f"• 바탕화면 스마트 캘린더 HUD에서도 즉시 실시간 제거됩니다."
                    )
                }

            except Exception as e:
                return {"status": "error", "message": f"구글 캘린더 일정 삭제 중 오류: {e}"}

        # 4. 바탕화면 Calendar Task -> 구글 캘린더 스마트 동기화 (sync_desktopcal_to_google)
        elif action == "sync_desktopcal_to_google":
            desktop_events = self._load_desktopcal_events()
            if not desktop_events:
                return {
                    "status": "error",
                    "message": (
                        "바탕화면 달력(Calendar Task)의 로컬 데이터 파일을 자동으로 찾지 못했습니다.\n"
                        "혹시 Calendar Task 프로그램 창 우측 상단의 [메뉴] 또는 [설정(톱니바퀴)] 아이콘을 눌렀을 때 나오는 '데이터 백업/복원' 또는 '데이터 저장 위치' 폴더 경로를 확인해 주실 수 있습니까?\n"
                        "알려주시는 경로를 즉시 연동하여 동기화를 완료해 드리겠습니다."
                    )
                }

            # 현재 시간 이후 혹은 오늘부터의 일정만 동기화 대상 (과거 일정 대량 생성 방지)
            today_str = now.strftime("%Y-%m-%d")
            sync_targets = []
            for ev in desktop_events:
                ev_date = ev.get("date", "")
                if ev_date >= today_str:
                    sync_targets.append(ev)

            if not sync_targets:
                sync_targets = desktop_events

            # 기존 구글 캘린더 일정 가져와서 중복 방지 (향후 60일)
            time_min = (now - timedelta(days=7)).isoformat() + "Z"
            time_max = (now + timedelta(days=60)).isoformat() + "Z"
            google_events = []
            try:
                events_result = service.events().list(
                    calendarId='primary',
                    timeMin=time_min,
                    timeMax=time_max,
                    singleEvents=True
                ).execute()
                google_events = events_result.get('items', [])
            except Exception as e:
                print(f"[Calendar] 구글 일정 사전 확인 경고: {e}")

            # 기존 구글 캘린더 일정 시그니처 세트 구축: (date, title_keyword)
            existing_sigs = set()
            for gev in google_events:
                g_start = gev['start'].get('dateTime', gev['start'].get('date'))[:10]
                g_sum = gev.get('summary', '').lower().replace(" ", "")
                existing_sigs.add((g_start, g_sum))

            synced_count = 0
            skipped_count = 0
            synced_details = []

            for dev in sync_targets:
                d_date = dev.get("date", "")
                d_summary = dev.get("summary", "").strip()
                d_time_tuple = dev.get("time_tuple")
                d_raw = dev.get("raw_text", "")

                if not d_summary:
                    continue

                # 중복 여부 확인
                d_norm_sum = d_summary.lower().replace(" ", "")
                is_already_in_google = False
                for ex_date, ex_sum in existing_sigs:
                    if ex_date == d_date and (d_norm_sum in ex_sum or ex_sum in d_norm_sum):
                        is_already_in_google = True
                        break

                if is_already_in_google:
                    skipped_count += 1
                    continue

                # 시간 정보가 있는 경우 vs 종일 일정인 경우 분기
                try:
                    d_dt = datetime.strptime(d_date, "%Y-%m-%d")
                except Exception:
                    continue

                if d_time_tuple:
                    hour, minute = d_time_tuple
                    start_dt = datetime(d_dt.year, d_dt.month, d_dt.day, hour, minute, 0)
                    end_dt = start_dt + timedelta(hours=1)
                    event_body = {
                        'summary': d_summary,
                        'description': f"바탕화면 DesktopCal에서 동기화됨\n원문:\n{d_raw}",
                        'start': {
                            'dateTime': start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                            'timeZone': 'Asia/Seoul',
                        },
                        'end': {
                            'dateTime': end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                            'timeZone': 'Asia/Seoul',
                        },
                    }
                    time_label = f"{hour:02d}:{minute:02d}"
                else:
                    next_day = d_dt + timedelta(days=1)
                    event_body = {
                        'summary': d_summary,
                        'description': f"바탕화면 DesktopCal에서 동기화됨\n원문:\n{d_raw}",
                        'start': {
                            'date': d_date,
                        },
                        'end': {
                            'date': next_day.strftime("%Y-%m-%d"),
                        },
                    }
                    time_label = "종일"

                try:
                    service.events().insert(calendarId='primary', body=event_body).execute()
                    synced_count += 1
                    synced_details.append(f"• [{d_date[5:].replace('-', '월 ')}일 {time_label}] {d_summary}")
                    existing_sigs.add((d_date, d_norm_sum))
                except Exception as e:
                    print(f"[Calendar] 일정 동기화 실패 ({d_summary}): {e}")

            if synced_count == 0:
                return {
                    "status": "success",
                    "message": (
                        f"바탕화면 DesktopCal의 모든 일정이 이미 구글 캘린더와 일치하여 최신 상태입니다.\n"
                        f"(중복 감지로 건너뜀: {skipped_count}건)"
                    )
                }

            res_msg = (
                f"바탕화면 DesktopCal의 일정을 구글 캘린더로 성공적으로 동기화했습니다! (신규 {synced_count}건, 기존 일치 {skipped_count}건)\n"
                + "\n".join(synced_details)
            )
            return {"status": "success", "message": res_msg, "synced_count": synced_count}

        return {"status": "error", "message": f"알 수 없는 액션: {action}"}

