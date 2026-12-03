"""
tools/plugins/parcel_tracker_tool.py
[Track 1] 택배 · 배송 통합 추적기 (CJ대한통운 · 우체국 · 한진 · 로젠 · 롯데 · 편의점택배 등)
- 송장번호 등록(register), 실시간 배송 상태 조회(check), 목록 조회(list), 삭제(delete)를 지원합니다.
- data/parcels.json에 미완료 배송을 보관하며, proactive_daemon이 30분 주기로 상태 변경
  (집하 → 배송 출발 → 배송 완료)을 감지해 능동 알림을 푸시합니다.
"""

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx

from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PARCELS_FILE = PROJECT_ROOT / "data" / "parcels.json"
TRACKER_API_BASE = "https://apis.tracker.delivery/carriers"

COURIER_MAP: Dict[str, Tuple[str, str]] = {
    "cj": ("kr.cjlogistics", "CJ대한통운"),
    "대한통운": ("kr.cjlogistics", "CJ대한통운"),
    "cj대한통운": ("kr.cjlogistics", "CJ대한통운"),
    "우체국": ("kr.epost", "우체국택배"),
    "우체국택배": ("kr.epost", "우체국택배"),
    "한진": ("kr.hanjin", "한진택배"),
    "한진택배": ("kr.hanjin", "한진택배"),
    "로젠": ("kr.logen", "로젠택배"),
    "로젠택배": ("kr.logen", "로젠택배"),
    "롯데": ("kr.lotte", "롯데택배"),
    "롯데택배": ("kr.lotte", "롯데택배"),
    "gs": ("kr.cvsnet", "GS25편의점택배"),
    "gs25": ("kr.cvsnet", "GS25편의점택배"),
    "cu": ("kr.cupost", "CU편의점택배"),
    "경동": ("kr.kdexp", "경동택배"),
    "쿠팡": ("kr.coupangls", "쿠팡 로켓배송"),
}

_parcel_lock = threading.Lock()


def resolve_courier(raw_carrier: str) -> Tuple[str, str]:
    key = (raw_carrier or "cj").strip().lower().replace(" ", "")
    for k, val in COURIER_MAP.items():
        if k in key:
            return val
    return ("kr.cjlogistics", raw_carrier.strip() or "CJ대한통운")


def normalize_tracking_number(raw: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", (raw or "").strip())


def _load_parcels(file_path: Path = PARCELS_FILE) -> List[Dict[str, Any]]:
    if not file_path.exists():
        return []
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_parcels(parcels: List[Dict[str, Any]], file_path: Path = PARCELS_FILE) -> None:
    with _parcel_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(parcels, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


async def fetch_tracking_status_async(carrier_id: str, tracking_number: str) -> Dict[str, Any]:
    """Delivery Tracker API로 실시간 배송 상태를 조회하고, 실패 시 네이버 조회 링크로 안전 폴백합니다."""
    naver_url = f"https://search.naver.com/search.naver?query=택배조회+{tracking_number}"
    url = f"{TRACKER_API_BASE}/{carrier_id}/tracks/{tracking_number}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                state = (data.get("state") or {}).get("text") or "조회됨"
                progresses = data.get("progresses") or []
                latest = progresses[-1] if progresses else {}
                loc = (latest.get("location") or {}).get("name") or ""
                desc = latest.get("description") or ""
                tm = latest.get("time") or ""
                delivered = "완료" in state
                return {
                    "ok": True,
                    "status_text": state,
                    "location": loc,
                    "description": desc,
                    "time": tm,
                    "delivered": delivered,
                    "tracking_url": naver_url,
                }
            return {
                "ok": False,
                "status_text": "조회 대기(미등록/집하 전)",
                "location": "",
                "description": f"택배사 응답 코드 {resp.status_code} (아직 집하 전이거나 송장번호 확인 필요)",
                "time": "",
                "delivered": False,
                "tracking_url": naver_url,
            }
    except Exception as e:
        return {
            "ok": False,
            "status_text": "실시간 조회 일시 불가",
            "location": "",
            "description": str(e)[:120],
            "time": "",
            "delivered": False,
            "tracking_url": naver_url,
        }


async def poll_parcel_updates(file_path: Path = PARCELS_FILE) -> List[Dict[str, Any]]:
    """proactive_daemon에서 호출되어 미완료 택배의 상태 변경을 감지합니다."""
    parcels = _load_parcels(file_path)
    changed_events: List[Dict[str, Any]] = []
    dirty = False

    for p in parcels:
        if p.get("delivered"):
            continue
        live = await fetch_tracking_status_async(p["carrier_id"], p["tracking_number"])
        if not live.get("ok"):
            continue
        new_status = live["status_text"]
        old_status = p.get("last_status", "")
        p["last_checked"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        if new_status and new_status != old_status:
            p["last_status"] = new_status
            p["last_location"] = live.get("location", "")
            p["delivered"] = bool(live.get("delivered", False))
            dirty = True
            changed_events.append({
                "item_name": p.get("item_name") or p["tracking_number"],
                "carrier_name": p.get("carrier_name"),
                "old_status": old_status or "등록됨",
                "new_status": new_status,
                "location": live.get("location", ""),
            })
        elif dirty is False:
            dirty = True

    if dirty:
        _save_parcels(parcels, file_path)
    return changed_events


class ParcelTrackerTool(BaseTool):
    def __init__(self, file_path: Path = PARCELS_FILE):
        super().__init__()
        self.file_path = file_path

    @property
    def name(self) -> str:
        return "parcel_tracker"

    @property
    def description(self) -> str:
        return (
            "택배·배송 통합 추적기 도구 (CJ대한통운·우체국·한진·로젠·롯데·편의점택배 등 지원). "
            "송장번호 등록(register), 실시간 배송 조회(check), 등록된 택배 목록(list), 삭제(delete)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["register", "check", "list", "delete"],
                    "description": "'register'(송장 등록 및 조회), 'check'(실시간 상태 갱신), 'list'(목록), 'delete'(삭제)",
                },
                "tracking_number": {
                    "type": "string",
                    "description": "운송장 번호 (숫자)",
                },
                "carrier": {
                    "type": "string",
                    "description": "택배사 이름 (예: 'CJ대한통운', '우체국', '한진', '로젠', '롯데', 'GS25', 'CU')",
                },
                "item_name": {
                    "type": "string",
                    "description": "주문 상품 별칭 (예: '키보드', '전공책')",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "list").strip().lower()
        parcels = _load_parcels(self.file_path)

        if action == "register":
            num = normalize_tracking_number(str(kwargs.get("tracking_number") or ""))
            if len(num) < 8:
                return {"status": "error", "message": "유효한 운송장 번호(8자리 이상)를 입력해 주세요."}
            carrier_id, carrier_name = resolve_courier(str(kwargs.get("carrier") or "CJ대한통운"))
            item_name = str(kwargs.get("item_name") or f"{carrier_name} 택배").strip()

            live = await fetch_tracking_status_async(carrier_id, num)
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

            # 중복 송장 갱신
            existing = next((p for p in parcels if p.get("tracking_number") == num), None)
            record = existing or {
                "id": f"pcl_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{len(parcels) + 1}",
                "tracking_number": num,
                "created_at": now_str,
            }
            record.update({
                "item_name": item_name,
                "carrier_id": carrier_id,
                "carrier_name": carrier_name,
                "last_status": live["status_text"],
                "last_location": live.get("location", ""),
                "delivered": bool(live.get("delivered", False)),
                "tracking_url": live["tracking_url"],
                "last_checked": now_str,
            })
            if not existing:
                parcels.append(record)
            _save_parcels(parcels, self.file_path)
            return {
                "status": "success",
                "parcel": record,
                "live_detail": live,
                "message": (
                    f"📦 '{item_name}' ({carrier_name} · {num}) 택배를 등록했습니다. "
                    f"현재 상태: {live['status_text']} ({live.get('location') or '위치 확인 중'}). "
                    f"배송 상태가 바뀌면 자동으로 알려드리겠습니다."
                ),
            }

        if action == "check":
            num = normalize_tracking_number(str(kwargs.get("tracking_number") or ""))
            item_q = str(kwargs.get("item_name") or "").strip().lower()
            targets = parcels
            if num:
                targets = [p for p in parcels if p.get("tracking_number") == num]
            elif item_q:
                targets = [p for p in parcels if item_q in str(p.get("item_name", "")).lower()]

            if not targets:
                return {"status": "empty", "message": "조회할 등록된 택배가 없습니다. 먼저 송장번호를 등록해 주세요."}

            updated_list = []
            for p in targets:
                live = await fetch_tracking_status_async(p["carrier_id"], p["tracking_number"])
                p["last_checked"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                if live.get("ok"):
                    p["last_status"] = live["status_text"]
                    p["last_location"] = live.get("location", "")
                    p["delivered"] = bool(live.get("delivered", False))
                updated_list.append({"parcel": p, "live": live})
            _save_parcels(parcels, self.file_path)
            return {"status": "success", "count": len(updated_list), "results": updated_list}

        if action == "list":
            if not parcels:
                return {"status": "empty", "parcels": [], "message": "현재 추적 중인 택배가 없습니다."}
            return {"status": "success", "count": len(parcels), "parcels": parcels}

        if action == "delete":
            num = normalize_tracking_number(str(kwargs.get("tracking_number") or ""))
            item_q = str(kwargs.get("item_name") or "").strip().lower()
            kept = [
                p for p in parcels
                if not ((num and p.get("tracking_number") == num) or (item_q and item_q in str(p.get("item_name", "")).lower()))
            ]
            if len(kept) == len(parcels):
                return {"status": "not_found", "message": "삭제할 택배 항목을 찾지 못했습니다."}
            _save_parcels(kept, self.file_path)
            return {"status": "success", "message": f"택배 추적 항목 {len(parcels) - len(kept)}건을 삭제했습니다."}

        return {"status": "error", "message": f"지원하지 않는 택배 추적 작업입니다: {action}"}
