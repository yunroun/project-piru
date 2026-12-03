"""
tools/plugins/wellness_tracker_tool.py
[Track 1] 식단 · 수분 · 운동 루틴 트래커 (갤럭시 워치 + 하루 마감 체크인 연동)
- 물 섭취(ml/잔), 식사 메뉴, 운동 종목/시간을 data/wellness_logs.json에 일별로 누적 기록합니다.
- 오늘의 달성률 조회 시 갤럭시 워치 건강 지표(health_store)와 최근 하루 마감 컨디션을 함께 결합해
  컨디션 맞춤 저녁 메뉴·스트레칭·수분 보충 조언을 제공합니다.
"""

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from core.health_store import health_store
from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
WELLNESS_FILE = PROJECT_ROOT / "data" / "wellness_logs.json"

_well_lock = threading.Lock()


def _load_wellness(file_path: Path = WELLNESS_FILE) -> Dict[str, Any]:
    if not file_path.exists():
        return {"goals": {"water_ml": 2000, "workout_min": 30}, "days": {}}
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("goals", {"water_ml": 2000, "workout_min": 30})
            data.setdefault("days", {})
            return data
    except Exception:
        pass
    return {"goals": {"water_ml": 2000, "workout_min": 30}, "days": {}}


def _save_wellness(data: Dict[str, Any], file_path: Path = WELLNESS_FILE) -> None:
    with _well_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


def _ensure_day(data: Dict[str, Any], day_str: str) -> Dict[str, Any]:
    days = data.setdefault("days", {})
    if day_str not in days:
        days[day_str] = {"water_ml": 0, "meals": [], "workouts": []}
    return days[day_str]


class WellnessTrackerTool(BaseTool):
    def __init__(self, file_path: Path = WELLNESS_FILE):
        super().__init__()
        self.file_path = file_path

    @property
    def name(self) -> str:
        return "wellness_tracker"

    @property
    def description(self) -> str:
        return (
            "식단 · 수분 · 운동 루틴 트래커 도구 (갤럭시 워치 건강 데이터 + 하루 마감 체크인 연동). "
            "물 섭취 기록(log_water), 식단 기록(log_meal), 운동 기록(log_workout), "
            "오늘 수분/운동 달성률 및 워치 컨디션 기반 맞춤 식단·스트레칭 추천용 현황 조회(today_status), "
            "일일 목표 설정(set_goals)을 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["log_water", "log_meal", "log_workout", "today_status", "set_goals"],
                    "description": "수행할 웰니스 트래커 작업",
                },
                "water_ml": {
                    "type": "integer",
                    "description": "log_water 시 마신 물 양(ml, 1잔=250ml 기본) 또는 set_goals 시 일일 목표(ml)",
                },
                "menu": {
                    "type": "string",
                    "description": "log_meal 시 먹은 식사/간식 메뉴",
                },
                "activity": {
                    "type": "string",
                    "description": "log_workout 시 운동 종목 (예: '러닝', '웨이트', '스트레칭', '걷기')",
                },
                "minutes": {
                    "type": "integer",
                    "description": "log_workout 시 운동 시간(분) 또는 set_goals 시 일일 운동 목표(분)",
                },
                "note": {
                    "type": "string",
                    "description": "식사/운동 추가 메모 (선택)",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "today_status").strip().lower()
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        hm = now.strftime("%H:%M")

        data = _load_wellness(self.file_path)
        goals = data["goals"]
        day = _ensure_day(data, today)

        if action == "log_water":
            ml = max(50, int(kwargs.get("water_ml") or 250))
            day["water_ml"] = int(day.get("water_ml") or 0) + ml
            _save_wellness(data, self.file_path)
            goal_ml = int(goals.get("water_ml") or 2000)
            pct = round((day["water_ml"] / goal_ml) * 100.0, 1) if goal_ml else 0.0
            return {
                "status": "success",
                "today_water_ml": day["water_ml"],
                "water_goal_ml": goal_ml,
                "water_percent": pct,
                "message": f"수분 섭취 +{ml}ml 기록 완료! 오늘 누적 {day['water_ml']}ml / 목표 {goal_ml}ml ({pct}%)",
            }

        if action == "log_meal":
            menu = str(kwargs.get("menu") or "").strip()
            note = str(kwargs.get("note") or "").strip()
            if not menu:
                return {"status": "error", "message": "기록할 식사 메뉴(menu)를 입력해 주세요."}
            day["meals"].append({"time": hm, "menu": menu, "note": note})
            _save_wellness(data, self.file_path)
            return {
                "status": "success",
                "meals_today": day["meals"],
                "message": f"오늘 식단({hm})에 '{menu}'을(를) 기록했습니다 (오늘 총 {len(day['meals'])}끼).",
            }

        if action == "log_workout":
            activity = str(kwargs.get("activity") or "운동").strip()
            mins = max(1, int(kwargs.get("minutes") or 30))
            note = str(kwargs.get("note") or "").strip()
            day["workouts"].append({"time": hm, "activity": activity, "minutes": mins, "note": note})
            _save_wellness(data, self.file_path)
            total_min = sum(int(w.get("minutes") or 0) for w in day["workouts"])
            goal_min = int(goals.get("workout_min") or 30)
            pct = round((total_min / goal_min) * 100.0, 1) if goal_min else 0.0
            return {
                "status": "success",
                "today_workout_min": total_min,
                "workout_goal_min": goal_min,
                "workout_percent": pct,
                "message": f"운동 '{activity}' {mins}분 기록 완료! 오늘 누적 {total_min}분 / 목표 {goal_min}분 ({pct}%)",
            }

        if action == "set_goals":
            if kwargs.get("water_ml"):
                goals["water_ml"] = max(500, int(kwargs["water_ml"]))
            if kwargs.get("minutes"):
                goals["workout_min"] = max(10, int(kwargs["minutes"]))
            _save_wellness(data, self.file_path)
            return {
                "status": "success",
                "goals": goals,
                "message": f"일일 웰니스 목표를 설정했습니다: 수분 {goals['water_ml']}ml · 운동 {goals['workout_min']}분",
            }

        if action == "today_status":
            from core.workflows.daily_checkin_flow import daily_checkin_flow
            water_ml = int(day.get("water_ml") or 0)
            goal_ml = int(goals.get("water_ml") or 2000)
            workout_min = sum(int(w.get("minutes") or 0) for w in day.get("workouts", []))
            goal_min = int(goals.get("workout_min") or 30)
            return {
                "status": "success",
                "date": today,
                "water": {"current_ml": water_ml, "goal_ml": goal_ml, "percent": round((water_ml / goal_ml) * 100, 1) if goal_ml else 0},
                "workout": {"current_min": workout_min, "goal_min": goal_min, "percent": round((workout_min / goal_min) * 100, 1) if goal_min else 0, "items": day.get("workouts", [])},
                "meals": day.get("meals", []),
                "galaxy_watch_health": health_store.get_latest() or "동기화된 워치 데이터 없음",
                "recent_checkin": daily_checkin_flow.get_recent(2),
                "instruction": "위 수분/운동 달성률, 식단, 워치 컨디션을 종합하여 오늘 부족한 부분과 컨디션 맞춤 저녁 메뉴 또는 5분 스트레칭을 실용적으로 추천하십시오.",
            }

        return {"status": "error", "message": f"지원하지 않는 웰니스 트래커 작업입니다: {action}"}
