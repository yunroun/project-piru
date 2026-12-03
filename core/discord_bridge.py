"""
core/discord_bridge.py
디스코드 원격 봇 & 웹훅 능동 알림 브리지
- 모드 A (Webhook 푸시 — 추가 패키지 불필요):
  .env에 DISCORD_WEBHOOK_URL만 넣어도 피루 능동 알림(일정·워치·브리핑)이 디스코드 채널로 전송됩니다.
- 모드 B (양방향 DM/채널 봇 — 선택 패키지 discord.py 필요):
  .env에 DISCORD_BOT_TOKEN과 DISCORD_ALLOWED_USER_IDS를 넣으면 디스코드 DM으로 피루와 직접 대화·첨부 분석이 가능합니다.
- 둘 다 비어 있으면 완전 휴면(부하 0%)합니다.
"""

import asyncio
import mimetypes
import os
from typing import Any, List, Optional, Set

import httpx

from core.event_bus import PiruEvent, event_bus
from core.memory import memory


MAX_DISCORD_LEN = 1900
MAX_DISCORD_FILE_BYTES = 10 * 1024 * 1024


def _parse_ids(raw: str) -> Set[str]:
    return {item.strip() for item in (raw or "").split(",") if item.strip()}


def chunk_discord_text(text: str, max_len: int = MAX_DISCORD_LEN) -> List[str]:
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


class DiscordBridge:
    def __init__(self):
        self.bot_token: str = ""
        self.allowed_ids: Set[str] = set()
        self.alert_channel_id: str = ""
        self.webhook_url: str = ""
        self._brain = None
        self._client = None
        self._task: Optional[asyncio.Task] = None
        self._subscribed: bool = False

    def _reload_env(self) -> None:
        self.bot_token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
        self.allowed_ids = _parse_ids(os.getenv("DISCORD_ALLOWED_USER_IDS", ""))
        self.alert_channel_id = os.getenv("DISCORD_ALERT_CHANNEL_ID", "").strip()
        self.webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

    def start(self, brain: Any) -> bool:
        """server.py startup에서 호출됩니다. 토큰/웹훅이 없으면 조용히 비활성화됩니다."""
        self._reload_env()
        if not self.bot_token and not self.webhook_url:
            return False

        self._brain = brain
        if not self._subscribed:
            event_bus.subscribe("proactive.alert", self._on_proactive_event)
            event_bus.subscribe("subagent.completed", self._on_proactive_event)
            self._subscribed = True

        if self.webhook_url and not self.bot_token:
            print("[DiscordBridge] 디스코드 웹훅(Webhook) 능동 알림 브리지 활성화됨")
            return True

        if self.bot_token:
            try:
                import discord  # type: ignore
            except ImportError:
                print(
                    "[DiscordBridge Info] DISCORD_BOT_TOKEN이 설정되었으나 'discord.py' 패키지가 설치되어 있지 않습니다. "
                    "양방향 디스코드 봇을 쓰려면 `pip install discord.py`를 실행해 주세요."
                )
                return bool(self.webhook_url)

            if self._task and not self._task.done():
                return True
            self._task = asyncio.create_task(self._run_bot(discord))
            print("[DiscordBridge] 디스코드 양방향 원격 봇 가동 시작")
            return True

        return False

    async def send_webhook_alert(self, text: str) -> bool:
        if not self.webhook_url:
            return False
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                for part in chunk_discord_text(text):
                    resp = await client.post(self.webhook_url, json={"content": part, "username": "피루 (Piru)"})
                    if resp.status_code not in (200, 204):
                        return False
            return True
        except Exception as e:
            print(f"[DiscordBridge Warning] 웹훅 전송 오류: {e}")
            return False

    async def _on_proactive_event(self, event: PiruEvent) -> None:
        self._reload_env()
        payload = event.payload or {}
        title = payload.get("title") or payload.get("worker") or "피루 알림"
        msg = payload.get("message") or payload.get("summary") or ""
        if not msg:
            return
        text = f"🔔 **[{title}]**\n{msg}"

        if self.webhook_url:
            await self.send_webhook_alert(text)

        if self._client and self._client.is_ready() and self.alert_channel_id:
            try:
                ch = self._client.get_channel(int(self.alert_channel_id))
                if ch is None:
                    ch = await self._client.fetch_channel(int(self.alert_channel_id))
                if ch is not None:
                    for part in chunk_discord_text(text):
                        await ch.send(part)
            except Exception as e:
                print(f"[DiscordBridge Warning] 알림 채널 전송 실패: {e}")

    async def _run_bot(self, discord: Any) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.dm_messages = True
        client = discord.Client(intents=intents)
        self._client = client

        @client.event
        async def on_ready():
            print(f"[DiscordBridge] 디스코드 봇 로그인 완료: {client.user}")

        @client.event
        async def on_message(message):
            if message.author.bot:
                return
            user_id = str(message.author.id)
            content = (message.content or "").strip()

            # DM이거나 봇을 멘션한 메시지만 처리
            is_dm = isinstance(message.channel, discord.DMChannel)
            is_mentioned = client.user in getattr(message, "mentions", [])
            if not is_dm and not is_mentioned:
                return

            if is_mentioned and client.user:
                content = content.replace(f"<@{client.user.id}>", "").replace(f"<@!{client.user.id}>", "").strip()

            if content.lower() in ("!myid", "/myid"):
                await message.channel.send(
                    f"🆔 회원님의 디스코드 ID는 `{user_id}` 입니다.\n"
                    f"`.env`에 `DISCORD_ALLOWED_USER_IDS={user_id}`를 등록하고 서버를 재시작해 주세요."
                )
                return

            self._reload_env()
            if not self.allowed_ids or user_id not in self.allowed_ids:
                return

            if content.lower() in ("!new", "/new"):
                memory.clear_history("default")
                await message.channel.send("🔄 대화 기록을 초기화했습니다. 새로운 대화를 시작해 주세요.")
                return

            if not self._brain:
                return

            async with message.channel.typing():
                # 첨부 파일 처리
                if message.attachments:
                    att = message.attachments[0]
                    if att.size <= MAX_DISCORD_FILE_BYTES:
                        raw_bytes = await att.read()
                        mime_type = att.content_type or (mimetypes.guess_type(att.filename)[0] or "application/octet-stream")
                        reply = await self._brain.analyze_attachment(
                            filename=att.filename,
                            mime_type=mime_type,
                            raw_bytes=raw_bytes,
                            user_prompt=content or "이 파일의 핵심 내용을 요약해줘.",
                            session_id="default",
                        )
                        for part in chunk_discord_text(reply):
                            await message.channel.send(part)
                        return

                if not content:
                    return

                reply_parts: List[str] = []
                try:
                    async for chunk in self._brain.think_and_reply_stream(content, session_id="default"):
                        reply_parts.append(chunk)
                except Exception as e:
                    reply_parts = [f"처리 중 오류가 발생했습니다: {e}"]

                final_reply = "".join(reply_parts).strip() or "(응답 없음)"
                for part in chunk_discord_text(final_reply):
                    await message.channel.send(part)

        try:
            await client.start(self.bot_token)
        except asyncio.CancelledError:
            await client.close()
        except Exception as e:
            print(f"[DiscordBridge Warning] 디스코드 봇 실행 오류: {e}")


discord_bridge = DiscordBridge()
