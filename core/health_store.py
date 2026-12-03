"""
core/health_store.py
[Phase 4-C] 갤럭시 워치 / 삼성 헬스(Health Connect) 건강 데이터 저장소 & 컨디션 이상 감지
- 걸음 수, 심박수(BPM), 수면 점수, 수면 시간, 스트레스 지수를 data/galaxy_health.json에 누적 관리합니다.
- 수면 부족 또는 고심박 감지 시 EventBus('proactive.alert')로 능동 컨디션 케어 알림을 발행합니다.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.event_bus import event_bus

HEALTH_FILE = Path(__file__).resolve().parent.parent / "data" / "galaxy_health.json"


class GalaxyHealthStore:
    def __init__(self):
        self.file_path = HEALTH_FILE
        self.file_path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> Dict[str, Any]:
        if not self.file_path.exists():
            return {"latest": {}, "history": []}
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("latest", {})
                    data.setdefault("history", [])
                    return data
        except Exception:
            pass
        return {"latest": {}, "history": []}

    def _save(self, data: Dict[str, Any]) -> None:
        tmp = self.file_path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        tmp.replace(self.file_path)

    def get_latest(self) -> Dict[str, Any]:
        return self._load().get("latest", {})

    def get_history(self, limit: int = 7) -> List[Dict[str, Any]]:
        return self._load().get("history", [])[-limit:]

    async def record_metrics(
        self,
        steps: Optional[int] = None,
        heart_rate_bpm: Optional[int] = None,
        sleep_score: Optional[int] = None,
        sleep_hours: Optional[float] = None,
        stress_level: Optional[int] = None,
        source: str = "galaxy_watch",
    ) -> Dict[str, Any]:
        """새 건강 지표를 병합 저장하고 이상 징후 시 능동 알림을 발행합니다."""
        data = self._load()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        today_str = datetime.now().strftime("%Y-%m-%d")

        latest = dict(data.get("latest", {}))
        if steps is not None:
            latest["steps"] = int(steps)
        if heart_rate_bpm is not None:
            latest["heart_rate_bpm"] = int(heart_rate_bpm)
        if sleep_score is not None:
            latest["sleep_score"] = int(sleep_score)
        if sleep_hours is not None:
            latest["sleep_hours"] = round(float(sleep_hours), 1)
        if stress_level is not None:
            latest["stress_level"] = int(stress_level)

        latest["date"] = today_str
        latest["source"] = source
        latest["updated_at"] = now_str
        data["latest"] = latest

        # 일자별 히스토리 갱신 (최근 30일 유지)
        history: List[Dict[str, Any]] = data.get("history", [])
        if history and history[-1].get("date") == today_str:
            history[-1] = dict(latest)
        else:
            history.append(dict(latest))
        data["history"] = history[-30:]
        self._save(data)

        # 능동 컨디션 이상 감지 -> EventBus 푸시
        if heart_rate_bpm is not None and int(heart_rate_bpm) >= 115:
            await event_bus.publish(
                topic="proactive.alert",
                source="galaxy_health",
                payload={
                    "title": "❤️ 심박수 상승 감지",
                    "message": f"워치 기준 심박수가 {heart_rate_bpm} BPM으로 높게 측정되었습니다. 운동 중이 아니시라면 잠시 심호흡하며 휴식을 취해 주세요.",
                },
            )
        if sleep_score is not None and int(sleep_score) <= 55:
            await event_bus.publish(
                topic="proactive.alert",
                source="galaxy_health",
                payload={
                    "title": "😴 수면 회복 주의",
                    "message": f"오늘 수면 점수가 {sleep_score}점으로 낮은 편입니다. 오늘은 과도한 일정 욕심을 줄이고 뽀모도로 휴식을 꼭 챙기시는 게 좋겠습니다.",
                },
            )

        return latest


health_store = GalaxyHealthStore()
