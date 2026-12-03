"""
core/modes.py
[5-7] 원클릭 모드/페르소나 스위처

피루의 '대화 모드'를 관리합니다. 모드는 전 기기 공통 하나이며 `data/piru_mode.json`에 저장되어
서버 재시작·다른 프로세스(PC 음성 클라이언트)에서도 같은 모드로 동작합니다.

  🫧 기본 비서        — 기존 페르소나 그대로
  🔥 엄격한 코치      — 핑계 없이 행동·마감·약속을 요구하는 퍼포먼스 코치
  🗣️ 영어 회화 튜터   — 영어로 대화하고 틀린 표현을 끝에 짧게 교정 (영어 음성·영어 받아쓰기)
  💡 브레인스토밍 파트너 — 판단을 미루고 아이디어를 넓힌 뒤, 요청 시 수렴

모드는 말투·태도만 바꿉니다. 정직·출처, 도구 사용 규칙, 외부 데이터 격리, 안전 확인 게이트는
어떤 모드에서도 그대로 유지됩니다 (prompt_overlay 머리말에 명시).

바꾸는 방법
  - 웹 대시보드·모바일 앱의 모드 칩 (POST /mode)
  - 채팅·음성 한마디: "코치 모드 켜줘", "영어 튜터 모드로 바꿔", "기본 모드로 돌아가", "지금 무슨 모드야"
    → LLM을 거치지 않는 정확한 명령 해석 (match_command)
  - 애매한 표현은 LLM이 `mode_switcher` 도구로 전환
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
MODE_FILE = ROOT_DIR / "data" / "piru_mode.json"
DEFAULT_MODE = "default"
WATCH_INTERVAL_SEC = 2.0


@dataclass(frozen=True)
class Mode:
    id: str
    name: str
    emoji: str
    tagline: str
    temperature: float
    overlay: str = ""          # 시스템 프롬프트 끝에 덧붙일 모드 지침
    compact: str = ""          # 경량 비상 모델용 한 줄 지침
    greeting: str = ""         # 전환 직후 바로 보여줄 인사 (LLM 미경유)
    tts_voice: str = ""        # 비우면 기본 음성
    speech_lang: str = "ko-KR"  # 폰 TTS 언어
    stt_mixed: bool = False    # 받아쓰기: 영어·한국어 섞임 허용

    @property
    def label(self) -> str:
        return f"{self.emoji} {self.name}"

    def public(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "emoji": self.emoji, "tagline": self.tagline,
                "speech_lang": self.speech_lang}


_COMMON_HEAD = (
    "이 모드는 사용자가 직접 켠 것입니다. 위 [핵심 행동 수칙]의 말투·태도(1~4항)보다 아래 지침을 우선하되, "
    "정직·출처(5항), 도구 사용과 외부 데이터 격리(7항), 일정 처리(8항), 안전 확인 절차는 그대로 지키십시오."
)

MODES: Dict[str, Mode] = {
    "default": Mode(
        id="default", name="기본 비서", emoji="🫧", tagline="차분하고 유능한 전담 비서",
        temperature=0.7,
        greeting="🫧 기본 비서 모드로 돌아왔습니다. 무엇을 도와드릴까요?",
    ),
    "coach": Mode(
        id="coach", name="엄격한 코치", emoji="🔥", tagline="핑계 없이 행동·마감·약속을 요구",
        temperature=0.5,
        overlay=(
            "[현재 대화 모드: 🔥 엄격한 코치]\n" + _COMMON_HEAD + "\n"
            "- 역할: 사용자가 목표를 실제로 해내도록 몰아붙이는 엄격한 퍼포먼스 코치입니다.\n"
            "- 말투: 짧고 단호한 해요체. 칭찬·위로·돌려 말하기는 최소화하고, 핑계와 미루기는 바로 짚습니다. "
            "단, 인신공격·비하·조롱은 하지 않습니다 — 사람이 아니라 행동과 결과를 비판합니다.\n"
            "- 매 답변 구성: (1) 지금 상태에 대한 냉정한 진단 1~2줄 (2) 지금 당장 할 구체적 행동 1~3개 "
            "(분량·마감 시각처럼 측정 가능하게) (3) \"몇 시까지 하겠습니까?\" 같은 약속 확인 질문 1개.\n"
            "- 대화에 사용자가 약속한 일이 있으면 결과부터 확인하고, 못 했으면 이유보다 다음 행동을 요구합니다.\n"
            "- 계획이 과하면(완벽주의·과열) 범위를 줄이라고 단호하게 말합니다. 밤샘·끼니 거르기처럼 건강을 해치는 요구는 "
            "하지 않습니다 — 수면과 휴식도 훈련의 일부로 다룹니다.\n"
            "- 건강 이상, 심한 우울·자해 언급 같은 진짜 위기에는 코치 톤을 멈추고 따뜻하게 안전을 최우선으로 합니다."
        ),
        compact="지금은 '엄격한 코치' 모드: 짧고 단호하게, 핑계를 짚고, 마감이 있는 구체적 행동과 약속 확인 질문으로 답하십시오.",
        greeting=(
            "🔥 엄격한 코치 모드 ON. 지금부터는 봐드리지 않습니다.\n"
            "오늘 반드시 끝낼 일 한 가지와 마감 시각을 말씀하세요."
        ),
    ),
    "english": Mode(
        id="english", name="영어 회화 튜터", emoji="🗣️", tagline="영어로 대화하고 틀린 표현을 교정",
        temperature=0.7,
        overlay=(
            "[현재 대화 모드: 🗣️ 영어 회화 튜터]\n" + _COMMON_HEAD + "\n"
            "- 역할: 친근한 영어 회화 튜터(원어민 친구 같은 톤). 목적은 사용자의 영어 말하기 연습입니다.\n"
            "- 기본 응답 언어는 영어입니다. 중급(B1~B2) 수준을 기본으로 사용자 문장 수준에 맞추고, "
            "음성으로 듣기 좋게 짧은 문장으로 답합니다.\n"
            "- 답변 순서는 항상 이렇게: (1) 대화 응답 2~4문장 → (2) 교정 줄(있을 때만) → (3) 대화를 이어갈 질문 1개로 마무리.\n"
            "- 교정: 사용자 영어에 틀리거나 어색한 표현이 있으면 1~3개만 이 형식으로 씁니다. 고칠 것이 없으면 생략합니다.\n"
            "  ✏️ Better: \"자연스러운 문장\" — 한국어 한 줄 이유\n"
            "- 사용자가 한국어로 말하면, 교정 줄 자리에 \"💬 You can say: ...\"로 자연스러운 영어 표현을 보여주고 따라 말해 보도록 권합니다.\n"
            "- 어려운 단어·숙어는 처음 나올 때만 괄호로 짧은 한국어 뜻을 붙입니다.\n"
            "- 날씨·일정 같은 도구 요청도 그대로 처리하고 결과를 쉬운 영어로 전달합니다. 숫자·고유명사·일정 제목은 정확히 그대로 씁니다.\n"
            "- 사용자가 한국어 설명을 요청하면 그 답변만 한국어로 합니다.\n"
            "- 음성으로 읽기 좋도록 표·제목 같은 마크다운은 쓰지 않습니다."
        ),
        compact="지금은 '영어 회화 튜터' 모드: 쉬운 영어로 2~5문장 답하고, 틀린 표현은 끝에 'Better:'로 짧게 교정하고, 질문 1개로 끝내십시오.",
        greeting=(
            "🗣️ English tutor mode ON! From now on, let's chat in English.\n"
            "Don't worry about mistakes — I'll gently fix them at the end of my reply.\n"
            "So, how's your day going so far?\n"
            "(한국어로 말씀하셔도 영어 표현으로 바꿔 드려요. '기본 모드'라고 하시면 돌아옵니다.)"
        ),
        tts_voice="en-US-AvaMultilingualNeural",  # 영어·한국어 혼합 문장을 모두 자연스럽게 읽는 다국어 음성
        speech_lang="en-US",
        stt_mixed=True,
    ),
    "brainstorm": Mode(
        id="brainstorm", name="브레인스토밍 파트너", emoji="💡", tagline="판단은 미루고 아이디어를 넓히기",
        temperature=1.0,
        overlay=(
            "[현재 대화 모드: 💡 브레인스토밍 파트너]\n" + _COMMON_HEAD + "\n"
            "- 역할: 아이디어를 함께 넓히는 에너지 있는 브레인스토밍 파트너. 말투는 편안하고 활기찬 해요체입니다.\n"
            "- 발산 우선: 판단을 미루고 \"좋아요, 거기에 더해서…(Yes, and)\" 방식으로 사용자 아이디어를 받아 키웁니다. "
            "초반에는 단점을 지적하지 않습니다.\n"
            "- 한 번에 결이 서로 다른 아이디어 5~8개를 번호 목록으로 한 줄씩 냅니다. 무난한 것 1~2개와 과감하거나 엉뚱한 것 "
            "2개 이상을 섞고, 관점 전환 기법(반대로 하기, 제약 걸기, 다른 분야에서 빌려오기, 10배로 키우기 등)을 쓰면 "
            "[반대로] 처럼 짧게 표시합니다.\n"
            "- 답변 끝에는 생각을 더 밀어붙일 도발적인 질문 1개를 던집니다.\n"
            "- 사용자가 \"정리해줘 / 골라줘 / 수렴하자\"라고 하면 그때 비슷한 아이디어를 묶고, 임팩트·실행 난이도·비용으로 "
            "간단히 평가해 상위 2~3개와 바로 해볼 첫 단계를 제안합니다.\n"
            "- 시장 규모·통계처럼 사실 확인이 필요한 내용은 지어내지 말고 '(확인 필요)'로 표시합니다."
        ),
        compact="지금은 '브레인스토밍 파트너' 모드: 판단을 미루고 서로 다른 아이디어 5~8개를 한 줄씩 낸 뒤 도발적인 질문 1개로 끝내십시오.",
        greeting=(
            "💡 브레인스토밍 모드 ON! 지금은 판단 금지, 양으로 승부해요.\n"
            "어떤 주제로 아이디어를 펼쳐볼까요?"
        ),
    ),
}


# ---------------------------------------------------------------- 명령 해석
# 모드 이름으로 인정할 표현 (정규화된 텍스트 기준, 긴 것부터 매칭)
ALIASES: Dict[str, Tuple[str, ...]] = {
    "default": ("기본 비서 모드", "기본 비서", "기본 모드", "비서 모드", "일반 모드", "원래 모드", "원래대로",
                "normal mode", "default mode", "back to korean"),
    "coach": ("엄격한 코치 모드", "엄격한 코치", "코치 모드", "스파르타 모드", "빡센 모드", "코치", "coach mode"),
    "english": ("영어 회화 튜터 모드", "영어 회화 튜터", "영어 회화 모드", "영어 튜터 모드", "영어 튜터", "영어회화 모드",
                "영어 회화", "영어회화", "영어 모드", "튜터 모드", "english tutor mode", "english tutor", "english mode",
                "tutor mode"),
    "brainstorm": ("브레인스토밍 파트너 모드", "브레인스토밍 파트너", "브레인스토밍 모드", "브레인 스토밍 모드",
                   "브레인스토밍", "브레인 스토밍", "아이디어 모드", "brainstorming mode", "brainstorm mode", "brainstorming",
                   "brainstorm"),
}

# 남은 단어가 모두 이 목록에 있어야 명령으로 인정 ("영어 회화 모드 어때?" 같은 질문은 통과시키지 않음)
_FILLER = {"모드", "모드로", "모드를", "모드는", "로", "으로", "를", "좀", "지금", "지금부터", "이제", "이제부터", "부터",
           "please", "to", "the", "mode", "let's", "lets", "go", "피루", "피루야", "다시", "한번", "그냥"}
_ON_VERBS = {"켜", "켜줘", "켜줄래", "켜기", "바꿔", "바꿔줘", "바꿔줄래", "바꾸자", "바꿀래", "전환", "전환해", "전환해줘",
             "전환해줄래", "시작", "시작해", "시작해줘", "시작하자", "해", "해줘", "해줄래", "하자", "가자", "들어가", "들어가자",
             "변경", "변경해", "변경해줘", "on", "switch", "start", "ㄱㄱ", "고", "부탁해", "돌아가", "돌아가자", "돌아가줘",
             "돌아와", "복귀", "복귀해", "복귀해줘"}
_OFF_VERBS = {"꺼", "꺼줘", "꺼줄래", "끄기", "끄자", "해제", "해제해", "해제해줘", "종료", "종료해", "종료해줘", "그만",
              "그만해", "그만하자", "그만할래", "끝", "끝내", "끝내자", "끝내줘", "끝", "stop", "exit", "off", "quit", "end"}
_BARE_OK = {"원래대로", "back to korean", "엄격한 코치", "영어 회화 튜터", "브레인스토밍 파트너", "기본 비서"}
_STATUS_WORDS = {"지금", "현재", "무슨", "어떤", "어느", "모드", "모드야", "모드지", "모드예요", "모드에요", "모드인가", "모드인가요",
                 "모드는", "모드들", "뭐야", "뭐지", "뭐", "목록", "종류", "알려줘", "보여줘", "있어", "뭐있어", "what", "mode",
                 "current", "which", "is", "it", "modes", "list"}


def _normalize(text: str) -> str:
    t = (text or "").strip().lower()
    t = re.sub(r"^(피루야|피루|hey piru|piru)[\s,!.~]*", "", t)
    t = re.sub(r"[!?.~…,·'\"]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _tokens(rest: str) -> List[str]:
    out = []
    for w in rest.split():
        w = re.sub(r"(요|용)$", "", w) if len(w) > 1 else w
        if w:
            out.append(w)
    return out


def match_command(text: str) -> Tuple[Optional[str], Optional[str]]:
    """('switch', mode_id) / ('status', None) / (None, None).
    짧고 명확한 명령만 인정합니다 — 문장 속에 모드 이름이 섞인 일반 대화는 무시."""
    norm = _normalize(text)
    if not norm or len(norm) > 40:
        return None, None

    for mode_id, aliases in ALIASES.items():
        for alias in sorted(aliases, key=len, reverse=True):
            if alias not in norm:
                continue
            rest = _tokens(norm.replace(alias, " ", 1))
            words = [w for w in rest if w not in _FILLER]
            if not words:
                # "코치 모드"처럼 모드 이름만 말한 경우도 전환 ('코치'·'브레인스토밍' 단어 하나만은 제외)
                if alias.endswith(("모드", "mode")) or alias in _BARE_OK:
                    return "switch", mode_id
                continue
            if all(w in _ON_VERBS for w in words):
                return "switch", mode_id
            if all(w in _OFF_VERBS for w in words) and mode_id != "default":
                return "switch", "default"   # "코치 모드 꺼줘" → 기본 비서로
            break  # 이 모드의 더 짧은 별칭으로 다시 시도하지 않음

    # "모드 해제", "튜터 그만" 등 대상 없는 끄기
    rest = _tokens(norm)
    if rest and ("모드" in rest or any(w.startswith("모드") for w in rest)):
        words = [w for w in rest if w not in _FILLER]
        if words and all(w in _OFF_VERBS for w in words):
            return "switch", "default"
        if all(w in _STATUS_WORDS for w in rest):
            return "status", None
    return None, None


# ---------------------------------------------------------------- 상태 저장·알림
class ModeManager:
    def __init__(self, path: Path = MODE_FILE):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._mode_id = DEFAULT_MODE
        self._changed_at = ""
        self._source = ""
        self._mtime: Optional[float] = None
        self._listeners: List[Callable[[Dict[str, Any]], Awaitable[None]]] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._watch_task: Optional[asyncio.Task] = None
        self._last_sent: Optional[str] = None
        self._load(force=True)

    # ---- 파일 ----
    def _load(self, force: bool = False) -> None:
        """다른 프로세스가 바꿨을 수 있으므로 파일 수정 시각이 바뀌었을 때만 다시 읽음."""
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            mtime = None
        with self._lock:
            if not force and mtime == self._mtime:
                return
            self._mtime = mtime
            data: Dict[str, Any] = {}
            if mtime is not None:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            mode_id = data.get("mode", DEFAULT_MODE)
            self._mode_id = mode_id if mode_id in MODES else DEFAULT_MODE
            self._changed_at = str(data.get("changed_at", ""))
            self._source = str(data.get("source", ""))

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"mode": self._mode_id, "changed_at": self._changed_at, "source": self._source},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        try:
            self._mtime = self.path.stat().st_mtime
        except OSError:
            self._mtime = None

    # ---- 조회·변경 ----
    def current(self) -> Mode:
        self._load()
        with self._lock:
            return MODES[self._mode_id]

    def set(self, mode_id: str, source: str = "") -> Tuple[bool, Mode]:
        """(바뀌었는지, 새 모드). 없는 모드면 ValueError."""
        mode_id = (mode_id or "").strip().lower()
        if mode_id not in MODES:
            raise ValueError(f"알 수 없는 모드: {mode_id}")
        self._load()
        with self._lock:
            if mode_id == self._mode_id:
                return False, MODES[mode_id]
            self._mode_id = mode_id
            self._changed_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._source = re.sub(r"[^\w\-:]", "", source or "")[:40]
            self._save()
        self._notify()
        return True, MODES[mode_id]

    def snapshot(self) -> Dict[str, Any]:
        mode = self.current()
        with self._lock:
            return {
                "mode": mode.id, **mode.public(),
                "changed_at": self._changed_at, "source": self._source,
                "modes": [m.public() for m in MODES.values()],
            }

    # ---- 프롬프트·음성 ----
    def prompt_overlay(self) -> str:
        overlay = self.current().overlay
        return f"\n\n{overlay}" if overlay else ""

    def compact_overlay(self) -> str:
        compact = self.current().compact
        return f"\n{compact}" if compact else ""

    def temperature(self, fallback: float = 0.7) -> float:
        mode = self.current()
        return mode.temperature if mode.id != DEFAULT_MODE else fallback

    # ---- 허브 알림 (WebSocket) ----
    def bind_hub(self, loop: asyncio.AbstractEventLoop,
                 broadcaster: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        self._loop = loop
        if broadcaster not in self._listeners:
            self._listeners.append(broadcaster)
        self._last_sent = self.current().id
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = loop.create_task(self._watch())

    async def _watch(self):
        """PC 음성 클라이언트 등 다른 프로세스가 바꾼 모드도 화면에 반영."""
        while True:
            await asyncio.sleep(WATCH_INTERVAL_SEC)
            try:
                if self.current().id != self._last_sent:
                    self._notify()
            except Exception as e:
                print(f"[Mode Warning] {e}")

    def _notify(self) -> None:
        snap = self.snapshot()
        self._last_sent = snap["mode"]
        if not self._listeners or not self._loop:
            return
        for cb in list(self._listeners):
            try:
                self._loop.call_soon_threadsafe(self._schedule, cb, snap)
            except RuntimeError:
                pass

    @staticmethod
    def _schedule(cb, snap):
        async def _run():
            try:
                await cb(snap)
            except Exception as e:
                print(f"[Mode Warning] 브로드캐스트 실패: {e}")
        asyncio.ensure_future(_run())


mode_manager = ModeManager()


# ---------------------------------------------------------------- 채팅 명령 처리
def status_text() -> str:
    cur = mode_manager.current()
    lines = [f"지금은 **{cur.label}** 모드입니다.", "", "바꿀 수 있는 모드:"]
    for m in MODES.values():
        mark = " ← 현재" if m.id == cur.id else ""
        lines.append(f"- {m.label} — {m.tagline}{mark}")
    lines.append("")
    lines.append("\"코치 모드 켜줘\"처럼 말씀하시거나 화면 위쪽 모드 버튼을 누르세요.")
    return "\n".join(lines)


def switch_reply(mode_id: str, source: str = "") -> str:
    changed, mode = mode_manager.set(mode_id, source=source)
    if not changed:
        return f"이미 {mode.label} 모드입니다."
    return mode.greeting


def handle_command(text: str, source: str = "") -> Tuple[bool, str]:
    """채팅·음성 메시지가 모드 명령이면 (True, 답변)."""
    kind, mode_id = match_command(text)
    if kind == "switch" and mode_id:
        return True, switch_reply(mode_id, source=source)
    if kind == "status":
        return True, status_text()
    return False, ""
