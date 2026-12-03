"""
core/proactive_daemon.py
능동형 스케줄러 데몬 (Proactive Heartbeat Daemon)
- 사용자가 먼저 말 걸지 않아도 EventBus('proactive.alert')로 능동 브리핑을 발행합니다.
  1) 캘린더 캐시(data/calendar_cache.json) 기반 일정 시작 30분 전 임박 알림
  1-B) 장소가 있는 구글 캘린더 일정 30분 전 외출 코디·우산·미세먼지 마스크 브리핑
  2) 심야(01:00~04:59) 연속 작업 감지 시 1일 1회 번아웃 방지 휴식 권유
"""

import asyncio
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core.event_bus import event_bus
from core.memory import memory

CALENDAR_CACHE_FILE = Path(__file__).resolve().parent.parent / "data" / "calendar_cache.json"


class ProactiveDaemon:
    def __init__(self, check_interval_sec: int = 60):
        self.check_interval_sec = check_interval_sec
        self._task: Optional[asyncio.Task] = None
        self._notified_events: Set[str] = set()
        self._last_late_night_date: str = ""
        self._last_morning_date: str = ""
        self._last_quiz_nudge_slot: str = ""
        self._last_sub_alert_date: str = ""
        self._last_parcel_check_ts: float = 0.0
        self._last_pc_check_ts: float = 0.0
        self._last_pc_alert_ts: float = 0.0
        self._session_start_ts: float = 0.0
        self._last_fatigue_alert_ts: float = 0.0
        self._last_outing_fetch_ts: float = 0.0
        self._outing_events: List[Dict[str, Any]] = []
        self._notified_outings: Set[str] = set()
        self._last_backup_date: str = ""

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop())
        print(f"[ProactiveDaemon] 능동형 스케줄러 가동 시작 (점검 주기: {self.check_interval_sec}초)")

    async def _loop(self) -> None:
        while True:
            try:
                await self.check_once()
            except Exception as e:
                print(f"[ProactiveDaemon Warning] 주기 점검 오류: {e}")
            await asyncio.sleep(self.check_interval_sec)

    async def check_once(self) -> None:
        now = datetime.now()
        await self._check_upcoming_calendar_events(now)
        await self._check_outing_outfit(now)
        await self._check_morning_briefing_nudge(now)
        await self._check_spaced_repetition_quiz(now)
        await self._check_subscription_renewals(now)
        await self._check_parcel_updates()
        await self._check_custom_routines(now)
        await self._check_pc_resource_health()
        await self._check_daily_encrypted_backup(now)
        await self._check_continuous_work_fatigue(now)
        await self._check_late_night_burnout(now)

    async def _check_pc_resource_health(self) -> None:
        """5분마다 PC RAM 과점유(>=92%) · GPU 과열(>=85°C) · C: 용량 부족(<=10GB)을 점검해 30분 쿨다운으로 경고합니다."""
        now_ts = time.time()
        if (now_ts - self._last_pc_check_ts) < 300:
            return
        self._last_pc_check_ts = now_ts
        if (now_ts - self._last_pc_alert_ts) < 1800:
            return
        try:
            from tools.plugins.system_monitor_tool import collect_system_health_sync
            health = await asyncio.to_thread(collect_system_health_sync, False)
            critical = []
            ram_p = float((health.get("ram") or {}).get("percent") or 0)
            if ram_p >= 92.0:
                critical.append(f"RAM 점유율 {ram_p}% (메모리 부족 주의)")
            for g in health.get("gpus") or []:
                if g.get("temp_c") is not None and g["temp_c"] >= 85:
                    critical.append(f"GPU({g['name']}) 온도 {g['temp_c']}°C 과열 경고")
            for d in health.get("disks") or []:
                if d.get("drive") == "C:\\" and float(d.get("free_gb") or 999) <= 10.0:
                    critical.append(f"C: 드라이브 남은 공간 {d['free_gb']}GB 부족")
            if critical:
                self._last_pc_alert_ts = now_ts
                await event_bus.publish(
                    topic="proactive.alert",
                    source="pc_health_monitor",
                    payload={
                        "title": "⚠️ PC 리소스 헬스 경고",
                        "message": "노트북 리소스 이상이 감지되었습니다:\n- " + "\n- ".join(critical),
                    },
                )
        except Exception:
            pass

    async def _check_daily_encrypted_backup(self, now: datetime) -> None:
        """매일 1회 지정 시각(기본 03시 이후 최초 점검)에 data/ 암호화 스냅샷을 자동 생성합니다."""
        from core.config import settings

        if not getattr(settings, "BACKUP_ENABLED", True):
            return
        today_str = now.strftime("%Y-%m-%d")
        if self._last_backup_date == today_str:
            return
        if now.hour < int(getattr(settings, "BACKUP_HOUR", 3)):
            return
        try:
            from core.encrypted_backup import encrypted_backup

            if encrypted_backup.has_today_backup():
                self._last_backup_date = today_str
                return
            res = await asyncio.to_thread(encrypted_backup.create_backup, "auto")
            self._last_backup_date = today_str
            print(
                f"[ProactiveDaemon Backup] 일일 자동 암호화 백업 완료: "
                f"{res.get('filename')} ({res.get('file_count')}개 파일)"
            )
            if res.get("key_warning"):
                print(f"[ProactiveDaemon Backup Warning] {res['key_warning']}")
        except Exception as e:
            print(f"[ProactiveDaemon Backup Warning] 자동 백업 실패: {e}")

    async def _check_subscription_renewals(self, now: datetime) -> None:
        """매일 1회 3일 이내 결제 예정인 정기 구독/고정 지출을 점검해 리마인드를 발행합니다."""
        today_str = now.strftime("%Y-%m-%d")
        if self._last_sub_alert_date == today_str:
            return
        if now.hour < 9:
            return
        try:
            from tools.plugins.finance_ledger_tool import get_upcoming_subscriptions
            upcoming = get_upcoming_subscriptions(within_days=3, today=now.date())
        except Exception:
            return
        self._last_sub_alert_date = today_str
        if upcoming:
            lines = []
            for s in upcoming:
                d_label = "오늘 결제" if s["days_left"] == 0 else f"D-{s['days_left']}"
                lines.append(f"- {s['name']}: {int(s['amount']):,}원 (매월 {s['billing_day']}일 · {d_label})")
            await event_bus.publish(
                topic="proactive.alert",
                source="expense_ledger",
                payload={
                    "title": "💳 정기 결제 갱신 리마인드 (D-3 이내)",
                    "message": "곧 자동 결제될 구독 항목이 있습니다. 미사용 구독이라면 결제 전 미리 해지해 두세요:\n" + "\n".join(lines),
                },
            )

    async def _check_parcel_updates(self) -> None:
        """30분마다 미완료 택배 배송 상태 변경을 확인하고 변경 시 능동 알림을 발행합니다."""
        now_ts = time.time()
        if (now_ts - self._last_parcel_check_ts) < 1800:
            return
        self._last_parcel_check_ts = now_ts
        try:
            from tools.plugins.parcel_tracker_tool import poll_parcel_updates
            changes = await poll_parcel_updates()
            for ch in changes:
                loc = f" ({ch['location']})" if ch.get("location") else ""
                await event_bus.publish(
                    topic="proactive.alert",
                    source="parcel_tracker",
                    payload={
                        "title": f"📦 택배 상태 업데이트 · {ch['item_name']}",
                        "message": f"{ch['carrier_name']} 배송 상태가 변경되었습니다: {ch['old_status']} → **{ch['new_status']}**{loc}",
                    },
                )
        except Exception:
            pass

    async def _check_custom_routines(self, now: datetime) -> None:
        """사용자가 등록한 예약 복합 루틴(data/routines.json)을 시각에 맞춰 자동 실행합니다."""
        try:
            from tools.plugins.routine_tool import run_due_routines
            await run_due_routines(now)
        except Exception as e:
            print(f"[ProactiveDaemon Warning] 사용자 정의 루틴 점검 오류: {e}")

    async def _check_spaced_repetition_quiz(self, now: datetime) -> None:
        """아침(08:30~10:30) / 저녁(19:00~22:00) 활동 시 오늘 복습할 오답노트 카드가 있으면 알림 푸시"""
        slot = ""
        if (now.hour == 8 and now.minute >= 30) or now.hour == 9 or (now.hour == 10 and now.minute <= 30):
            slot = f"{now.strftime('%Y-%m-%d')}_AM"
        elif 19 <= now.hour <= 22:
            slot = f"{now.strftime('%Y-%m-%d')}_PM"
        if not slot or self._last_quiz_nudge_slot == slot:
            return
        if not memory.last_activity_ts or (time.time() - memory.last_activity_ts) > 600:
            return
        try:
            from tools.plugins.study_quiz_tool import get_due_card_count
            due_cnt = get_due_card_count(now.strftime("%Y-%m-%d"))
        except Exception:
            return
        if due_cnt > 0:
            self._last_quiz_nudge_slot = slot
            await event_bus.publish(
                topic="proactive.alert",
                source="proactive_daemon",
                payload={
                    "title": "📚 오늘의 망각곡선 복습 퀴즈 도착",
                    "message": f"오늘 복습 시점이 된 오답노트 카드가 {due_cnt}장 있습니다. '오늘 복습 퀴즈 내줘'라고 말씀하시면 3문제씩 가볍게 출제해 드리겠습니다.",
                },
            )

    async def _check_morning_briefing_nudge(self, now: datetime) -> None:
        """오전 08:00~09:30 사이 첫 활동 시 1일 1회 모닝 브리핑 안내 푸시"""
        today_str = now.strftime("%Y-%m-%d")
        if self._last_morning_date == today_str:
            return
        if (now.hour == 8) or (now.hour == 9 and now.minute <= 30):
            if memory.last_activity_ts and (time.time() - memory.last_activity_ts) <= 600:
                self._last_morning_date = today_str
                await event_bus.publish(
                    topic="proactive.alert",
                    source="proactive_daemon",
                    payload={
                        "title": "☀️ 모닝 브리핑 준비 완료",
                        "message": "좋은 아침입니다! '아침 브리핑 해줘'라고 말씀하시면 오늘 날씨·일정·할 일·워치 컨디션을 한 번에 정리해 드리겠습니다.",
                    },
                )

    async def _check_continuous_work_fatigue(self, now: datetime) -> None:
        """90분 이상 휴식 없이 연속 대화·작업이 이어지면 스트레칭/물 한 잔 휴식 권유"""
        now_ts = time.time()
        if not memory.last_activity_ts or (now_ts - memory.last_activity_ts) > 1200:
            # 20분 이상 쉬었으면 연속 작업 세션 초기화
            self._session_start_ts = 0.0
            return
        if self._session_start_ts == 0.0:
            self._session_start_ts = memory.last_activity_ts
            return
        if (now_ts - self._session_start_ts) >= 5400 and (now_ts - self._last_fatigue_alert_ts) >= 5400:
            self._last_fatigue_alert_ts = now_ts
            await event_bus.publish(
                topic="proactive.alert",
                source="proactive_daemon",
                payload={
                    "title": "💧 90분 연속 집중 감지",
                    "message": "90분 넘게 쉬지 않고 몰입 중이십니다. 5분만 자리에서 일어나 물 한 잔 마시고 눈을 쉬어주시면 다음 집중력이 훨씬 좋아집니다.",
                },
            )

    @staticmethod
    def _iter_cached_events(cache: Any) -> List[Tuple[str, datetime]]:
        """calendar_cache.json에서 (제목, 시작 시각) 목록을 뽑습니다.
        - HUD 형식: {"YYYY-MM": {"YYYY-MM-DD": [{"summary", "time": "HH:MM" | "종일"}]}}
        - 레거시 형식: {"events": [{"summary", "start": ISO | {"dateTime": ISO}}]} 또는 리스트
        종일 일정은 제외합니다."""
        out: List[Tuple[str, datetime]] = []
        legacy = cache.get("events") if isinstance(cache, dict) else cache
        if isinstance(legacy, list):
            for ev in legacy:
                if not isinstance(ev, dict):
                    continue
                start_raw = ev.get("start") or ev.get("start_time") or ""
                if isinstance(start_raw, dict):
                    start_raw = start_raw.get("dateTime") or ""
                if not isinstance(start_raw, str) or "T" not in start_raw:
                    continue
                try:
                    clean_iso = start_raw.replace("Z", "").split("+")[0]
                    out.append((ev.get("summary") or ev.get("title") or "예정된 일정", datetime.fromisoformat(clean_iso)))
                except Exception:
                    continue
            return out
        if not isinstance(cache, dict):
            return out
        for month_val in cache.values():
            if not isinstance(month_val, dict):
                continue
            for day_str, ev_list in month_val.items():
                if not isinstance(ev_list, list):
                    continue
                for ev in ev_list:
                    t = str((ev or {}).get("time", "")) if isinstance(ev, dict) else ""
                    if ":" not in t:
                        continue
                    try:
                        out.append((ev.get("summary") or "예정된 일정", datetime.strptime(f"{day_str} {t}", "%Y-%m-%d %H:%M")))
                    except Exception:
                        continue
        return out

    async def _refresh_outing_events(self) -> None:
        """10분마다 구글 캘린더에서 향후 3시간 이내, 실제 장소(location)가 있는 일정을 캐시합니다."""
        now_ts = time.time()
        if (now_ts - self._last_outing_fetch_ts) < 600:
            return
        self._last_outing_fetch_ts = now_ts

        def _fetch() -> List[Dict[str, Any]]:
            from tools.plugins.calendar_tool import GoogleCalendarTool, TOKEN_FILE
            from tools.plugins.outfit_tool import is_physical_location
            # 토큰이 없으면 OAuth 브라우저 창이 백그라운드에서 뜨므로 데몬에서는 조회하지 않습니다.
            if not TOKEN_FILE.exists():
                return []
            service, _status = GoogleCalendarTool()._get_calendar_service()
            if not service:
                return []
            local_now = datetime.now().astimezone()
            res = service.events().list(
                calendarId="primary",
                timeMin=local_now.isoformat(),
                timeMax=(local_now + timedelta(hours=3)).isoformat(),
                singleEvents=True,
                orderBy="startTime",
            ).execute()
            events = []
            for ev in res.get("items", []):
                start_raw = (ev.get("start") or {}).get("dateTime")
                location = (ev.get("location") or "").strip()
                if not start_raw or not is_physical_location(location):
                    continue
                start_dt = datetime.fromisoformat(start_raw.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
                end_raw = (ev.get("end") or {}).get("dateTime")
                end_dt = (
                    datetime.fromisoformat(end_raw.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
                    if end_raw else start_dt + timedelta(hours=2)
                )
                events.append({
                    "id": ev.get("id", ""),
                    "summary": (ev.get("summary") or "외출 일정").strip(),
                    "location": location,
                    "start": start_dt,
                    "end": end_dt,
                })
            return events

        try:
            self._outing_events = await asyncio.to_thread(_fetch)
        except Exception as e:
            print(f"[ProactiveDaemon Warning] 외출 일정 조회 오류: {e}")

    async def _check_outing_outfit(self, now: datetime) -> None:
        """장소가 지정된 일정 시작 30분 전(이동 시간 고려 출발 직전)에 외출 코디·우산·마스크 브리핑을 발행합니다."""
        await self._refresh_outing_events()
        for ev in self._outing_events:
            diff_min = (ev["start"] - now).total_seconds() / 60.0
            if not (1.0 <= diff_min <= 35.0):
                continue
            ev_key = f"{ev['id']}|{ev['start'].strftime('%Y-%m-%d %H:%M')}"
            if ev_key in self._notified_outings:
                continue
            self._notified_outings.add(ev_key)
            try:
                from tools.plugins.outfit_tool import build_outing_advice
                duration = max(1, round((ev["end"] - now).total_seconds() / 3600.0))
                advice = await build_outing_advice(location=ev["location"], depart_at=now, duration_hours=duration)
            except Exception as e:
                print(f"[ProactiveDaemon Warning] 외출 코디 생성 오류: {e}")
                continue
            if advice.get("status") != "success":
                continue
            await event_bus.publish(
                topic="proactive.alert",
                source="outing_outfit_advisor",
                payload={
                    "title": f"🧥 외출 준비 · {ev['summary']} ({ev['start'].strftime('%H:%M')})",
                    "message": f"약 {int(round(diff_min))}분 뒤 '{ev['location']}'에서 일정이 있습니다. 나가기 전에 확인하세요.\n" + advice["message"],
                },
            )

    async def _check_upcoming_calendar_events(self, now: datetime) -> None:
        if not CALENDAR_CACHE_FILE.exists():
            return
        try:
            with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            return

        for summary, ev_dt in self._iter_cached_events(cache):
            diff_min = (ev_dt - now).total_seconds() / 60.0
            if 1.0 <= diff_min <= 30.0:
                ev_key = f"{summary}|{ev_dt.strftime('%Y-%m-%d %H:%M')}"
                if ev_key in self._notified_events:
                    continue
                self._notified_events.add(ev_key)
                await event_bus.publish(
                    topic="proactive.alert",
                    source="proactive_daemon",
                    payload={
                        "title": "📅 일정 30분 전 알림",
                        "message": f"약 {int(round(diff_min))}분 뒤({ev_dt.strftime('%H:%M')})에 '{summary}' 일정이 예정되어 있습니다. 준비를 시작해 보시는 건 어떨까요?",
                    },
                )

    async def _check_late_night_burnout(self, now: datetime) -> None:
        today_str = now.strftime("%Y-%m-%d")
        if not (1 <= now.hour <= 4):
            return
        if self._last_late_night_date == today_str:
            return
        # 최근 15분 이내에 실제 대화가 있었을 때만 능동 케어 발송
        if memory.last_activity_ts and (time.time() - memory.last_activity_ts) <= 900:
            self._last_late_night_date = today_str
            await event_bus.publish(
                topic="proactive.alert",
                source="proactive_daemon",
                payload={
                    "title": "🌙 심야 컨디션 케어",
                    "message": "벌써 새벽 시간대입니다. 완벽하게 끝내려다 과열되면 내일 집중력이 크게 떨어지니, 지금 작업 중인 단락만 저장하고 휴식을 취하시는 편이 좋습니다.",
                },
            )


proactive_daemon = ProactiveDaemon()
