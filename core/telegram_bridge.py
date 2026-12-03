"""
core/telegram_bridge.py
텔레그램 원격 양방향 봇 & 능동 알림 푸시 브리지
- 추가 패키지 없이 기존 httpx만으로 Telegram Bot API (Long-Polling)를 비동기 구동합니다.
- .env에 TELEGRAM_BOT_TOKEN이 없으면 완전 휴면(부하 0%)합니다.
- 보안: TELEGRAM_ALLOWED_USER_IDS에 등록된 허용 사용자의 숫자 ID에만 응답합니다.
  (처음 ID 확인을 위해 '/myid' 명령만 누구나 자신의 ID를 확인할 수 있습니다.)
"""

import asyncio
import mimetypes
import os
from typing import Any, Dict, List, Optional, Set

import httpx

from core.event_bus import PiruEvent, event_bus
from core.memory import memory


TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_TG_MESSAGE_LEN = 3900
MAX_TG_FILE_BYTES = 10 * 1024 * 1024  # 10MB


def parse_allowed_ids(raw: str) -> Set[str]:
    return {item.strip() for item in (raw or "").split(",") if item.strip()}


def chunk_text(text: str, max_len: int = MAX_TG_MESSAGE_LEN) -> List[str]:
    clean = (text or "").strip()
    if not clean:
        return ["(빈 응답)"]
    if len(clean) <= max_len:
        return [clean]
    chunks: List[str] = []
    remaining = clean
    while len(remaining) > max_len:
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at < max_len // 2:
            split_at = max_len
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


class TelegramBridge:
    def __init__(self):
        self.token: str = ""
        self.allowed_ids: Set[str] = set()
        self._brain = None
        self._task: Optional[asyncio.Task] = None
        self._offset: int = 0
        self._running: bool = False
        self._subscribed: bool = False

    def _reload_env(self) -> None:
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.allowed_ids = parse_allowed_ids(os.getenv("TELEGRAM_ALLOWED_USER_IDS", ""))

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def start(self, brain: Any) -> bool:
        """server.py startup에서 호출됩니다. 토큰이 없으면 조용히 비활성화됩니다."""
        self._reload_env()
        if not self.token:
            return False
        self._brain = brain
        if not self._subscribed:
            event_bus.subscribe("proactive.alert", self._on_proactive_event)
            event_bus.subscribe("subagent.completed", self._on_proactive_event)
            self._subscribed = True
        if self._task and not self._task.done():
            return True
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())
        if self.allowed_ids:
            print(f"[TelegramBridge] 텔레그램 원격 봇 가동 시작 (허용 ID: {len(self.allowed_ids)}명)")
        else:
            print("[TelegramBridge] 텔레그램 봇 가동됨 — 보안을 위해 봇에게 '/myid'를 보내 확인한 ID를 .env의 TELEGRAM_ALLOWED_USER_IDS에 등록해 주세요.")
        return True

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def send_message(self, chat_id: str, text: str) -> bool:
        if not self.token or not chat_id:
            return False
        url = f"{TELEGRAM_API_BASE}/bot{self.token}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                for part in chunk_text(text):
                    resp = await client.post(url, json={"chat_id": chat_id, "text": part})
                    if resp.status_code != 200:
                        print(f"[TelegramBridge Warning] sendMessage 실패 ({resp.status_code}): {resp.text[:200]}")
                        return False
            return True
        except Exception as e:
            print(f"[TelegramBridge Warning] 메시지 전송 오류: {e}")
            return False

    async def _send_typing(self, chat_id: str) -> None:
        url = f"{TELEGRAM_API_BASE}/bot{self.token}/sendChatAction"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(url, json={"chat_id": chat_id, "action": "typing"})
        except Exception:
            pass

    async def _download_file(self, file_id: str) -> Optional[bytes]:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r1 = await client.get(f"{TELEGRAM_API_BASE}/bot{self.token}/getFile", params={"file_id": file_id})
                if r1.status_code != 200:
                    return None
                info = r1.json().get("result") or {}
                file_path = info.get("file_path")
                file_size = int(info.get("file_size") or 0)
                if not file_path or file_size > MAX_TG_FILE_BYTES:
                    return None
                r2 = await client.get(f"{TELEGRAM_API_BASE}/file/bot{self.token}/{file_path}")
                if r2.status_code == 200:
                    return r2.content
        except Exception as e:
            print(f"[TelegramBridge Warning] 파일 다운로드 실패: {e}")
        return None

    async def _on_proactive_event(self, event: PiruEvent) -> None:
        if not self.token or not self.allowed_ids:
            return
        payload = event.payload or {}
        title = payload.get("title") or payload.get("worker") or "피루 알림"
        msg = payload.get("message") or payload.get("summary") or ""
        if not msg:
            return
        text = f"🔔 [{title}]\n{msg}"
        await asyncio.gather(*(self.send_message(uid, text) for uid in self.allowed_ids), return_exceptions=True)

    async def _poll_loop(self) -> None:
        url = f"{TELEGRAM_API_BASE}/bot{self.token}/getUpdates"
        while self._running:
            try:
                async with httpx.AsyncClient(timeout=35.0) as client:
                    resp = await client.get(
                        url,
                        params={"offset": self._offset, "timeout": 25, "allowed_updates": '["message"]'},
                    )
                if resp.status_code != 200:
                    await asyncio.sleep(5)
                    continue
                data = resp.json()
                if not data.get("ok"):
                    await asyncio.sleep(5)
                    continue
                for update in data.get("result", []):
                    upd_id = int(update.get("update_id", 0))
                    if upd_id >= self._offset:
                        self._offset = upd_id + 1
                    message = update.get("message")
                    if isinstance(message, dict):
                        asyncio.create_task(self._handle_message(message))
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[TelegramBridge Warning] 폴링 오류 (5초 후 재시도): {e}")
                await asyncio.sleep(5)

    async def _handle_message(self, message: Dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id = str(chat.get("id") or "")
        user_id = str(sender.get("id") or chat_id)
        if not chat_id:
            return

        text = str(message.get("text") or message.get("caption") or "").strip()

        # 1. ID 확인 명령 (/myid, /start)
        if text.lower().startswith("/myid"):
            await self.send_message(
                chat_id,
                f"🆔 회원님의 텔레그램 ID는 `{user_id}` 입니다.\n"
                f"`.env` 파일에 `TELEGRAM_ALLOWED_USER_IDS={user_id}` 를 등록하고 서버를 재시작하면 피루와 대화할 수 있습니다.",
            )
            return

        # 2. 화이트리스트 보안 검증
        self._reload_env()
        if not self.allowed_ids or (user_id not in self.allowed_ids and chat_id not in self.allowed_ids):
            if text.lower().startswith("/start"):
                await self.send_message(
                    chat_id,
                    f"🛡️ 피루 개인 전용 봇입니다.\n본인 계정이시라면 `.env`에 `TELEGRAM_ALLOWED_USER_IDS={user_id}`를 등록해 주세요.",
                )
            return

        if text.lower() in ("/start", "/help"):
            await self.send_message(
                chat_id,
                "안녕하세요! 피루 텔레그램 원격 브리지가 연결되었습니다.\n"
                "- 일반 대화·일정·이메일·노션·브리핑 모두 PC와 동일한 기억으로 응답합니다.\n"
                "- 사진·PDF·문서를 보내시면 바로 분석해 드립니다.\n"
                "- `/new`: 새 대화 시작 | `/myid`: 내 ID 확인",
            )
            return

        if text.lower() in ("/new", "/reset"):
            memory.clear_history("default")
            await self.send_message(chat_id, "🔄 대화 기록을 초기화했습니다. 새로운 대화를 시작해 주세요.")
            return

        if not self._brain:
            await self.send_message(chat_id, "피루 두뇌가 아직 초기화되지 않았습니다.")
            return

        await self._send_typing(chat_id)

        # 3. 사진 / 문서 첨부 처리
        photo_list = message.get("photo")
        document = message.get("document")
        if photo_list or document:
            file_id = ""
            filename = "telegram_file"
            mime_type = "application/octet-stream"
            if photo_list:
                file_id = photo_list[-1].get("file_id", "")
                filename = "telegram_photo.jpg"
                mime_type = "image/jpeg"
            elif document:
                file_id = document.get("file_id", "")
                filename = document.get("file_name") or "telegram_document"
                mime_type = document.get("mime_type") or (mimetypes.guess_type(filename)[0] or "application/octet-stream")

            raw_bytes = await self._download_file(file_id)
            if not raw_bytes:
                await self.send_message(chat_id, "파일 다운로드에 실패했거나 10MB 제한을 초과했습니다.")
                return
            reply = await self._brain.analyze_attachment(
                filename=filename,
                mime_type=mime_type,
                raw_bytes=raw_bytes,
                user_prompt=text or "이 파일의 핵심 내용을 요약해줘.",
                session_id="default",
            )
            await self.send_message(chat_id, reply)
            return

        if not text:
            return

        # 4. 일반 텍스트 → PiruBrain 실행
        reply_parts: List[str] = []
        try:
            async for chunk in self._brain.think_and_reply_stream(text, session_id="default"):
                reply_parts.append(chunk)
        except Exception as e:
            reply_parts = [f"처리 중 오류가 발생했습니다: {e}"]

        final_reply = "".join(reply_parts).strip() or "(응답 없음)"
        await self.send_message(chat_id, final_reply)


telegram_bridge = TelegramBridge()
