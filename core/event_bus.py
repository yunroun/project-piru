"""
core/event_bus.py
능동형 이벤트 블랙보드 버스 (Proactive Event Bus / Blackboard)
- 백그라운드 서브에이전트 완료, 타이머/일정 임박, 향후 워치 생체 신호 등의
  이벤트를 중앙 버스에 발행(Publish)하고, 연결된 기기(WebSocket/스팟라이트)로
  능동적으로 푸시할 수 있는 기반 인프라입니다.
"""

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional


EventCallback = Callable[["PiruEvent"], Awaitable[None]]


@dataclass
class PiruEvent:
    topic: str
    source: str
    payload: Dict[str, Any]
    session_id: Optional[str] = None
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class EventBus:
    def __init__(self, max_history: int = 50):
        self._subscribers: Dict[str, List[EventCallback]] = {}
        self.recent_events: Deque[PiruEvent] = deque(maxlen=max_history)

    def subscribe(self, topic: str, callback: EventCallback) -> None:
        """특정 토픽(또는 '*' 전체)에 비동기 리스너를 등록합니다."""
        listeners = self._subscribers.setdefault(topic, [])
        if callback not in listeners:
            listeners.append(callback)

    async def publish(
        self,
        topic: str,
        source: str,
        payload: Dict[str, Any],
        session_id: Optional[str] = None,
    ) -> PiruEvent:
        """이벤트를 블랙보드에 기록하고 구독자들에게 비동기 전파합니다."""
        event = PiruEvent(topic=topic, source=source, payload=payload, session_id=session_id)
        self.recent_events.append(event)

        callbacks = list(self._subscribers.get(topic, [])) + list(self._subscribers.get("*", []))
        if callbacks:
            await asyncio.gather(
                *(self._safe_invoke(cb, event) for cb in callbacks),
                return_exceptions=True,
            )
        return event

    async def _safe_invoke(self, cb: EventCallback, event: PiruEvent) -> None:
        try:
            await cb(event)
        except Exception as e:
            print(f"[EventBus Warning] 리스너 실행 오류 ({event.topic}): {e}")

    def get_recent(self, limit: int = 10) -> List[Dict[str, Any]]:
        items = list(self.recent_events)[-limit:]
        return [
            {
                "topic": e.topic,
                "source": e.source,
                "session_id": e.session_id,
                "timestamp": e.timestamp,
                "payload": e.payload,
            }
            for e in items
        ]


event_bus = EventBus()
