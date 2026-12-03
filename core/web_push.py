"""
core/web_push.py
[Phase 5-6] 모바일 웹 푸시 알림 (Web Push / VAPID)
- 스마트폰 PWA가 백그라운드이거나 화면이 꺼져 있어도, 능동 알림(proactive.alert)과
  백그라운드 워커 완료(subagent.completed)를 OS 알림 배너 + 진동으로 전달합니다.
- 별도 FCM 프로젝트 없이 브라우저 표준 Web Push(VAPID)를 사용합니다.
  (안드로이드 Chrome은 내부적으로 FCM 경로로 전달됩니다.)
- VAPID 키는 첫 실행 시 자동 생성되어 data/vapid_private.pem에 로컬 보관됩니다.
- 구독 정보는 data/push_subscriptions.json에 저장되며, 만료(404/410)된 구독은 자동 정리합니다.
- 주의: 브라우저 정책상 HTTPS(또는 localhost) 보안 연결에서만 구독할 수 있습니다.
"""

import asyncio
import base64
import json
import os
import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from core.config import BASE_DIR

DATA_DIR = BASE_DIR / "data"
VAPID_PRIVATE_FILE = DATA_DIR / "vapid_private.pem"
SUBSCRIPTIONS_FILE = DATA_DIR / "push_subscriptions.json"

# 푸시 서비스(FCM/Mozilla/Apple)가 운영자 연락처로 요구하는 VAPID 'sub' 클레임
VAPID_SUBJECT = os.getenv("PIRU_VAPID_SUBJECT", "mailto:piru-hub@localhost.localdomain").strip()
WEB_PUSH_ENABLED = os.getenv("PIRU_WEB_PUSH_ENABLED", "true").lower() in ("1", "true", "yes")

PUSH_TOPICS = ("proactive.alert", "subagent.completed")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class WebPushManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._vapid = None
        self._public_key_b64: str = ""
        # 푸시 생략 여부 판단기: (device_id) -> 해당 기기가 지금 화면에 보이는 상태로 연결돼 있는지
        self._is_device_visible: Callable[[str], bool] = lambda _device_id: False

    # ---------- 의존성 / 키 ----------
    @staticmethod
    def is_available() -> bool:
        try:
            import pywebpush  # noqa: F401
            import py_vapid  # noqa: F401
            return True
        except ImportError:
            return False

    def _ensure_vapid(self):
        if self._vapid is not None:
            return self._vapid
        from py_vapid import Vapid
        from cryptography.hazmat.primitives import serialization

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if VAPID_PRIVATE_FILE.exists():
            vapid = Vapid.from_file(str(VAPID_PRIVATE_FILE))
        else:
            vapid = Vapid()
            vapid.generate_keys()
            vapid.save_key(str(VAPID_PRIVATE_FILE))
            print("[WebPush] 새 VAPID 키를 생성했습니다 (data/vapid_private.pem).")
        raw_pub = vapid.public_key.public_bytes(
            encoding=serialization.Encoding.X962,
            format=serialization.PublicFormat.UncompressedPoint,
        )
        self._public_key_b64 = _b64url(raw_pub)
        self._vapid = vapid
        return vapid

    def get_public_key(self) -> str:
        self._ensure_vapid()
        return self._public_key_b64

    def bind_visibility_checker(self, checker: Callable[[str], bool]) -> None:
        self._is_device_visible = checker

    # ---------- 구독 저장소 ----------
    def _load(self) -> List[Dict[str, Any]]:
        if not SUBSCRIPTIONS_FILE.exists():
            return []
        try:
            data = json.loads(SUBSCRIPTIONS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, subs: List[Dict[str, Any]]) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SUBSCRIPTIONS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(subs, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SUBSCRIPTIONS_FILE)

    def list_subscriptions(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {"device_id": s.get("device_id"), "created_at": s.get("created_at"), "user_agent": s.get("user_agent", "")[:80]}
                for s in self._load()
            ]

    def add_subscription(self, subscription: Dict[str, Any], device_id: str = "android_phone", user_agent: str = "") -> int:
        endpoint = str(subscription.get("endpoint") or "")
        keys = subscription.get("keys") or {}
        if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
            raise ValueError("유효하지 않은 Web Push 구독 정보입니다.")
        with self._lock:
            subs = [s for s in self._load() if s.get("endpoint") != endpoint]
            subs.append({
                "endpoint": endpoint,
                "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]},
                "device_id": device_id,
                "user_agent": user_agent[:200],
                "created_at": datetime.now().isoformat(timespec="seconds"),
            })
            self._save(subs)
            return len(subs)

    def remove_subscription(self, endpoint: str) -> bool:
        with self._lock:
            subs = self._load()
            kept = [s for s in subs if s.get("endpoint") != endpoint]
            if len(kept) != len(subs):
                self._save(kept)
                return True
            return False

    # ---------- 발송 ----------
    def _send_one_sync(self, sub: Dict[str, Any], payload: Dict[str, Any], ttl: int, urgency: str) -> str:
        """'ok' | 'gone'(구독 만료) | 'error:<msg>'"""
        from pywebpush import webpush, WebPushException

        vapid = self._ensure_vapid()
        try:
            webpush(
                subscription_info={"endpoint": sub["endpoint"], "keys": sub["keys"]},
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=vapid,
                vapid_claims={"sub": VAPID_SUBJECT},
                ttl=ttl,
                headers={"Urgency": urgency},
                timeout=10,
            )
            return "ok"
        except WebPushException as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (404, 410):
                return "gone"
            return f"error:{status or ''} {str(e)[:120]}"
        except Exception as e:
            return f"error:{str(e)[:120]}"

    async def send(
        self,
        title: str,
        body: str,
        tag: str = "piru",
        url: str = "/mobile",
        ttl: int = 3600,
        urgency: str = "high",
        device_id: Optional[str] = None,
        skip_visible: bool = False,
    ) -> Dict[str, int]:
        """저장된 모든(또는 특정 기기) 구독으로 푸시를 보냅니다.
        skip_visible=True면 지금 피루 앱 화면이 열려 있는 기기는 WebSocket 카드로 충분하므로 건너뜁니다."""
        if not self.is_available():
            return {"sent": 0, "removed": 0, "failed": 0}
        with self._lock:
            subs = [s for s in self._load() if device_id is None or s.get("device_id") == device_id]
        if skip_visible:
            subs = [s for s in subs if not self._is_device_visible(str(s.get("device_id") or ""))]
        payload = {
            "title": title[:120],
            "body": body[:600],
            "tag": tag[:64],
            "url": url,
            "timestamp": int(datetime.now().timestamp() * 1000),
        }
        results = await asyncio.gather(
            *(asyncio.to_thread(self._send_one_sync, s, payload, ttl, urgency) for s in subs)
        ) if subs else []
        sent = removed = failed = 0
        for sub, res in zip(subs, results):
            if res == "ok":
                sent += 1
            elif res == "gone":
                removed += 1
                self.remove_subscription(sub["endpoint"])
            else:
                failed += 1
                print(f"[WebPush Warning] 발송 실패 ({sub.get('device_id')}): {res}")
        return {"sent": sent, "removed": removed, "failed": failed}

    async def on_event(self, event) -> None:
        """EventBus 리스너: 폰 화면에 피루 앱이 떠 있으면 WebSocket 카드로 충분하므로 푸시를 생략합니다."""
        if not WEB_PUSH_ENABLED:
            return
        p = event.payload or {}
        title = p.get("title") or ("백그라운드 워커 완료" if event.topic == "subagent.completed" else "🔔 피루 능동 알림")
        body = p.get("message") or p.get("summary") or ""
        # 마크다운 강조 기호는 OS 알림에서 그대로 보이므로 제거
        body = str(body).replace("**", "").replace("`", "")
        await self.send(title=str(title), body=body, tag=event.source or "piru", skip_visible=True)


web_push = WebPushManager()
