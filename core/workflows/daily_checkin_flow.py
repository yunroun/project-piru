"""
core/workflows/daily_checkin_flow.py
[Track 2] 1분 '오늘 하루 마감' 일일 회고 체크인 & 로그 저장소
- "오늘 하루 마감" / "하루 마감 기록: ..." 요청 시
  오늘 잘한 1가지, 소비/컨디션, 내일 최우선 1가지를 data/daily_logs.json에 원자적으로 누적 기록합니다.
- 저장된 최근 7일 기록은 weekly_review_flow(주간 회고)에 자동 반영됩니다.
"""

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

DAILY_LOGS_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "daily_logs.json"
_log_lock = threading.Lock()

CHECKIN_TRIGGERS = (
    "오늘 하루 마감",
    "하루 마감",
    "일일 회고",
    "오늘 마감 기록",
    "하루 정리 기록",
)


class DailyCheckinFlow:
    def _load(self) -> List[Dict[str, Any]]:
        if not DAILY_LOGS_FILE.exists():
            return []
        try:
            with open(DAILY_LOGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, logs: List[Dict[str, Any]]) -> None:
        DAILY_LOGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _log_lock:
            tmp = DAILY_LOGS_FILE.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(logs[-60:], f, ensure_ascii=False, indent=2)
            tmp.replace(DAILY_LOGS_FILE)

    def matches(self, user_message: str) -> bool:
        msg = (user_message or "").strip()
        return any(t in msg for t in CHECKIN_TRIGGERS)

    def get_recent(self, limit: int = 7) -> List[Dict[str, Any]]:
        return self._load()[-limit:]

    def record_entry(self, raw_text: str) -> Dict[str, Any]:
        today = datetime.now().strftime("%Y-%m-%d")
        entry = {
            "date": today,
            "logged_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "content": raw_text.strip(),
        }
        logs = self._load()
        if logs and logs[-1].get("date") == today:
            logs[-1]["content"] = (logs[-1]["content"] + "\n" + entry["content"]).strip()
            logs[-1]["logged_at"] = entry["logged_at"]
        else:
            logs.append(entry)
        self._save(logs)
        return entry

    def is_guide_only_request(self, user_message: str) -> bool:
        """사용자가 내용 없이 단순히 '오늘 하루 마감'만 입력한 경우 3가지 체크인 질문을 안내합니다."""
        clean = (user_message or "").strip()
        for t in CHECKIN_TRIGGERS:
            clean = clean.replace(t, "")
        clean = clean.replace("해줘", "").replace("할래", "").replace("시작", "").strip(" .!?")
        return len(clean) < 6

    def build_guide_message(self) -> str:
        return (
            "🌙 **1분 오늘 하루 마감 체크인**을 시작합니다.\n\n"
            "아래 3가지를 한 번에 편하게 적어주시면 `하루 마감 기록:`으로 저장해 두고 주말 주간 회고에 반영해 드리겠습니다:\n"
            "1. **오늘 가장 잘한 1가지** (작은 것도 좋습니다)\n"
            "2. **오늘 컨디션 / 지출 특이사항** (과열·충동소비 체크)\n"
            "3. **내일 무조건 먼저 끝낼 1순위 1개**\n\n"
            "예시: `하루 마감 기록: 1) 피루 깃허브 배포 완료 2) 컨디션 양호, 커피 1잔 3) 내일 오전 컴활 기출 1회 풀기`"
        )


daily_checkin_flow = DailyCheckinFlow()
