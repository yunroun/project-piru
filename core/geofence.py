"""
core/geofence.py
[5-6] 위치(지오펜싱) 기반 자동 트리거 엔진
- 등록한 장소(집·회사·학교 등)에 '도착(enter)' / '떠남(exit)'이 감지되면
  ① 장소별 자동 동작(루틴 스텝: 스마트홈·TV·앱·알림·브리핑 등)을 실행하고
  ② "회사 도착하면 보고서 제출 알려줘" 같은 장소 기반 리마인더를 능동 알림(웹 푸시)으로 보냅니다.
- 입력 경로 2가지:
  1) /location/event : MacroDroid·Tasker 등 안드로이드 자동화 앱의 '지오펜스 진입/이탈' 웹훅 (백그라운드에서도 동작, 권장)
  2) /location/update: 위경도 좌표 보고 (PWA가 화면에 떠 있을 때 또는 자동화 앱의 주기 보고) → 서버가 직접 진입/이탈 판정
- 웹 PWA는 브라우저 정책상 백그라운드 위치 접근이 불가하므로, 상시 자동 트리거는 1)번 경로가 필요합니다.
- 개인정보: 위치 '이력'은 저장하지 않고 마지막 위치 1건과 장소별 안/밖 상태만 data/geofences.json에 보관합니다.
- 안전: 무인 자동 실행이므로 도어락·가스밸브·보안 경보 등 보안 기기 제어와 고위험 도구는 차단합니다.
"""

import json
import math
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from core.config import BASE_DIR
from core.event_bus import event_bus

GEOFENCE_FILE = BASE_DIR / "data" / "geofences.json"

DEFAULT_RADIUS_M = 150
MIN_RADIUS_M, MAX_RADIUS_M = 50, 5000
MAX_ACCEPTED_ACCURACY_M = 500      # 이보다 부정확한 좌표로는 판정하지 않음 (실내 기지국 측위 등)
FLAP_GUARD_SEC = 180               # 경계에서 들락날락할 때 3분 내 반대 이벤트 무시
VALID_EVENTS = ("enter", "exit")

# 무인 위치 트리거에서 절대 자동 제어하지 않는 보안 기기 키워드
SECURITY_DEVICE_PATTERN = re.compile(
    r"(lock|door|garage|alarm|security|valve|gas|도어|현관|잠금|자물쇠|차고|경보|보안|가스|밸브)", re.IGNORECASE
)
ALLOWED_STEP_TYPES = ("open_app", "open_url", "volume", "deep_work", "pomodoro", "briefing", "notify", "tool", "tomorrow_check")

EVENT_LABEL = {"enter": "도착", "exit": "떠남"}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def blocked_step_reason(step: Dict[str, Any]) -> Optional[str]:
    """무인 위치 트리거에서 실행하면 안 되는 스텝이면 사유를, 괜찮으면 None을 반환합니다."""
    stype = str(step.get("type") or "").lower()
    if stype == "pc_power":
        return "PC 종료/절전은 위치 자동 트리거로 실행하지 않습니다 (피루 서버가 함께 꺼짐)"
    if stype not in ALLOWED_STEP_TYPES:
        return f"지원하지 않는 스텝 유형({stype})"
    if stype == "tool":
        from core.workflows.safe_action_guard import safe_action_guard
        tname = str(step.get("tool_name") or "")
        targs = step.get("args") if isinstance(step.get("args"), dict) else {}
        if safe_action_guard.is_high_risk(tname, targs):
            return f"고위험 도구({tname})는 위치 자동 트리거에서 실행 불가"
        if tname == "smart_home_controller":
            target = f"{targs.get('entity_id', '')} {targs.get('device_name', '')}"
            if SECURITY_DEVICE_PATTERN.search(target):
                return f"보안 기기('{target.strip()}')는 위치 자동 트리거로 제어하지 않습니다"
    return None


class GeofenceEngine:
    def __init__(self):
        self._lock = threading.Lock()

    # ---------- 저장소 ----------
    def _load(self) -> Dict[str, Any]:
        if not GEOFENCE_FILE.exists():
            return {"zones": [], "reminders": [], "state": {}, "last_location": None}
        try:
            data = json.loads(GEOFENCE_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        data.setdefault("zones", [])
        data.setdefault("reminders", [])
        data.setdefault("state", {})
        data.setdefault("last_location", None)
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        GEOFENCE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = GEOFENCE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(GEOFENCE_FILE)

    @staticmethod
    def _find_zone(data: Dict[str, Any], key: str) -> Optional[Dict[str, Any]]:
        k = (key or "").strip().lower().replace(" ", "")
        if not k:
            return None
        for z in data["zones"]:
            if z["id"] == key or z["name"].lower().replace(" ", "") == k:
                return z
        for z in data["zones"]:  # '우리 집' → '집' 같은 부분 일치
            name = z["name"].lower().replace(" ", "")
            if name in k or k in name:
                return z
        return None

    # ---------- 장소 관리 ----------
    def get_last_location(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._load().get("last_location")

    def add_zone(self, name: str, lat: float, lon: float, radius_m: int = DEFAULT_RADIUS_M) -> Dict[str, Any]:
        name = (name or "").strip()
        if not name:
            raise ValueError("장소 이름이 필요합니다.")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("위경도 범위가 올바르지 않습니다.")
        radius = int(max(MIN_RADIUS_M, min(MAX_RADIUS_M, radius_m or DEFAULT_RADIUS_M)))
        with self._lock:
            data = self._load()
            existing = next((z for z in data["zones"] if z["name"] == name), None)
            if existing:
                existing.update({"lat": lat, "lon": lon, "radius_m": radius})
                zone = existing
            else:
                zone = {
                    "id": uuid.uuid4().hex[:8],
                    "name": name,
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "radius_m": radius,
                    "on_enter": [],
                    "on_exit": [],
                    "enter_routine": "",
                    "exit_routine": "",
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                }
                data["zones"].append(zone)
            # 새/이동된 장소의 안/밖 상태는 현재 위치 기준으로 조용히 초기화 (등록 직후 오발동 방지)
            data["state"].pop(zone["id"], None)
            loc = data.get("last_location")
            if loc:
                inside = haversine_m(loc["lat"], loc["lon"], zone["lat"], zone["lon"]) <= zone["radius_m"]
                data["state"][zone["id"]] = {"status": "inside" if inside else "outside", "since": time.time()}
            self._save(data)
            return dict(zone)

    def delete_zone(self, key: str) -> Optional[str]:
        with self._lock:
            data = self._load()
            zone = self._find_zone(data, key)
            if not zone:
                return None
            data["zones"] = [z for z in data["zones"] if z["id"] != zone["id"]]
            data["reminders"] = [r for r in data["reminders"] if r["zone_id"] != zone["id"]]
            data["state"].pop(zone["id"], None)
            self._save(data)
            return zone["name"]

    def set_actions(self, key: str, event: str, steps: List[Dict[str, Any]], routine_name: str = "") -> Tuple[Dict[str, Any], List[str]]:
        if event not in VALID_EVENTS:
            raise ValueError("event는 enter 또는 exit이어야 합니다.")
        accepted, rejected = [], []
        for st in steps or []:
            if not isinstance(st, dict):
                continue
            reason = blocked_step_reason(st)
            if reason:
                rejected.append(reason)
            else:
                accepted.append(st)
        with self._lock:
            data = self._load()
            zone = self._find_zone(data, key)
            if not zone:
                raise KeyError(key)
            zone[f"on_{event}"] = accepted
            zone[f"{event}_routine"] = (routine_name or "").strip()
            self._save(data)
            return dict(zone), rejected

    def add_reminder(self, key: str, event: str, message: str, repeat: bool = False) -> Dict[str, Any]:
        if event not in VALID_EVENTS:
            raise ValueError("event는 enter 또는 exit이어야 합니다.")
        if not (message or "").strip():
            raise ValueError("리마인더 내용이 필요합니다.")
        with self._lock:
            data = self._load()
            zone = self._find_zone(data, key)
            if not zone:
                raise KeyError(key)
            rem = {
                "id": uuid.uuid4().hex[:6],
                "zone_id": zone["id"],
                "event": event,
                "message": message.strip()[:300],
                "repeat": bool(repeat),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            data["reminders"].append(rem)
            self._save(data)
            return {**rem, "zone_name": zone["name"]}

    def delete_reminder(self, reminder_id: str) -> bool:
        with self._lock:
            data = self._load()
            before = len(data["reminders"])
            data["reminders"] = [r for r in data["reminders"] if r["id"] != reminder_id]
            if len(data["reminders"]) != before:
                self._save(data)
                return True
            return False

    def status(self) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
        loc = data.get("last_location")
        zones = []
        for z in data["zones"]:
            st = data["state"].get(z["id"]) or {}
            dist = round(haversine_m(loc["lat"], loc["lon"], z["lat"], z["lon"])) if loc else None
            zones.append({
                "id": z["id"],
                "name": z["name"],
                "radius_m": z["radius_m"],
                "status": st.get("status", "unknown"),
                "distance_m": dist,
                "on_enter_steps": len(z.get("on_enter") or []),
                "on_exit_steps": len(z.get("on_exit") or []),
                "enter_routine": z.get("enter_routine") or "",
                "exit_routine": z.get("exit_routine") or "",
                "reminders": [
                    {"id": r["id"], "event": r["event"], "message": r["message"], "repeat": r["repeat"]}
                    for r in data["reminders"] if r["zone_id"] == z["id"]
                ],
            })
        age = None
        if loc:
            age = int(time.time() - float(loc.get("ts", 0)))
        return {"zones": zones, "last_location_age_sec": age, "last_location_source": (loc or {}).get("source")}

    # ---------- 입력 처리 ----------
    async def update_location(self, lat: float, lon: float, accuracy_m: Optional[float] = None, source: str = "unknown") -> Dict[str, Any]:
        """좌표 보고를 받아 장소별 진입/이탈을 판정하고 전환된 이벤트를 실행합니다."""
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("위경도 범위가 올바르지 않습니다.")
        transitions: List[Tuple[Dict[str, Any], str]] = []
        with self._lock:
            data = self._load()
            data["last_location"] = {
                "lat": round(lat, 6), "lon": round(lon, 6),
                "accuracy_m": accuracy_m, "source": source[:40], "ts": time.time(),
            }
            if accuracy_m is None or accuracy_m <= MAX_ACCEPTED_ACCURACY_M:
                now = time.time()
                for z in data["zones"]:
                    dist = haversine_m(lat, lon, z["lat"], z["lon"])
                    # 히스테리시스: 들어올 땐 반경 안, 나갈 땐 반경 + 여유(오차) 밖이어야 전환
                    margin = max(50.0, z["radius_m"] * 0.25, float(accuracy_m or 0))
                    st = data["state"].get(z["id"])
                    if dist <= z["radius_m"]:
                        new_status = "inside"
                    elif dist > z["radius_m"] + margin:
                        new_status = "outside"
                    else:
                        continue  # 경계 구간: 상태 유지
                    if st is None:
                        # 첫 판정은 상태만 기록 (서버 재시작·첫 보고 시 오발동 방지)
                        data["state"][z["id"]] = {"status": new_status, "since": now}
                        continue
                    if st["status"] != new_status and (now - float(st.get("since", 0))) >= FLAP_GUARD_SEC:
                        data["state"][z["id"]] = {"status": new_status, "since": now}
                        transitions.append((dict(z), "enter" if new_status == "inside" else "exit"))
            self._save(data)
        results = [await self._fire(z, ev, source) for z, ev in transitions]
        return {"accepted": True, "transitions": [{"zone": z["name"], "event": ev} for z, ev in transitions], "results": results}

    async def report_event(self, zone_key: str, event: str, source: str = "webhook") -> Dict[str, Any]:
        """자동화 앱이 직접 판정한 진입/이탈 이벤트를 받아 실행합니다."""
        event = (event or "").strip().lower()
        event = {"arrive": "enter", "arrived": "enter", "도착": "enter", "leave": "exit", "left": "exit", "떠남": "exit", "출발": "exit"}.get(event, event)
        if event not in VALID_EVENTS:
            raise ValueError("event는 enter 또는 exit이어야 합니다.")
        with self._lock:
            data = self._load()
            zone = self._find_zone(data, zone_key)
            if not zone:
                raise KeyError(zone_key)
            st = data["state"].get(zone["id"])
            new_status = "inside" if event == "enter" else "outside"
            now = time.time()
            if st and st["status"] == new_status and (now - float(st.get("since", 0))) < FLAP_GUARD_SEC:
                return {"zone": zone["name"], "event": event, "skipped": "중복 이벤트(3분 이내 동일 상태)"}
            data["state"][zone["id"]] = {"status": new_status, "since": now}
            self._save(data)
            zone = dict(zone)
        return await self._fire(zone, event, source)

    async def simulate(self, zone_key: str, event: str) -> Dict[str, Any]:
        """테스트 실행: 상태는 바꾸지 않고 동작·리마인더를 그대로 실행합니다 (1회성 리마인더는 소모되지 않음)."""
        with self._lock:
            zone = self._find_zone(self._load(), zone_key)
        if not zone:
            raise KeyError(zone_key)
        return await self._fire(dict(zone), event, "simulate", consume_reminders=False)

    # ---------- 실행 ----------
    async def _fire(self, zone: Dict[str, Any], event: str, source: str, consume_reminders: bool = True) -> Dict[str, Any]:
        from tools.plugins.routine_tool import execute_routine_steps, _load_routines

        label = EVENT_LABEL[event]
        logs: List[str] = []

        steps = [s for s in (zone.get(f"on_{event}") or []) if not blocked_step_reason(s)]
        routine_name = zone.get(f"{event}_routine") or ""
        if routine_name:
            routine = next((r for r in _load_routines() if r.get("name") == routine_name), None)
            if routine:
                safe_steps = []
                for s in routine.get("steps") or []:
                    reason = blocked_step_reason(s)
                    if reason:
                        logs.append(f"루틴 '{routine_name}' 스텝 차단: {reason}")
                    else:
                        safe_steps.append(s)
                steps = steps + safe_steps
            else:
                logs.append(f"연결된 루틴 '{routine_name}'을 찾지 못했습니다.")
        if steps:
            logs += await execute_routine_steps({"name": f"{zone['name']} {label}", "steps": steps})

        # 장소 기반 리마인더
        with self._lock:
            data = self._load()
            due = [r for r in data["reminders"] if r["zone_id"] == zone["id"] and r["event"] == event]
            if consume_reminders and due:
                done_ids = {r["id"] for r in due if not r.get("repeat")}
                data["reminders"] = [r for r in data["reminders"] if r["id"] not in done_ids]
                self._save(data)

        icon = "🏠" if event == "enter" else "🚶"
        lines = [f"'{zone['name']}' {label}이 감지되었습니다."]
        if due:
            lines.append("📌 이 장소 리마인더:")
            lines += [f"- {r['message']}" for r in due]
        if logs:
            lines.append("⚙️ 자동 실행:")
            lines += [f"- {l}" for l in logs]
        if due or logs:
            await event_bus.publish(
                topic="proactive.alert",
                source="geofence",
                payload={"title": f"{icon} {zone['name']} {label}", "message": "\n".join(lines)},
            )
        print(f"[Geofence] '{zone['name']}' {label} ({source}) · 리마인더 {len(due)}건 · 동작 {len(steps)}개")
        return {"zone": zone["name"], "event": event, "reminders": [r["message"] for r in due], "logs": logs}


geofence = GeofenceEngine()
