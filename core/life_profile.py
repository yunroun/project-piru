"""
core/life_profile.py
사용자 마스터 프로필(data/master_profile.json) 관리 모듈입니다.
- 사주·2027 운세에서 정제한 핵심 성향 / 조언 플레이북 / 피루의 비판적 검토
- 대화 중 피루가 판단해 추가하는 개인적인 이야기(life_notes)
- 매 대화마다 주입되는 '핵심 요약(core context)'은 짧게 유지하고,
  상세 내용은 life_codex 도구로 필요할 때만 조회합니다. (토큰·외부 전송 최소화)
"""

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
PROFILE_FILE = DATA_DIR / "master_profile.json"

# 프로필에 절대 저장하지 않을 민감 식별자 키워드 (주민번호, 계좌, 비밀번호 등)
SENSITIVE_PATTERNS = [
    "주민등록", "주민번호", "계좌번호", "비밀번호", "패스워드", "password",
    "카드번호", "cvc", "api key", "api_key", "otp", "인증번호", "여권번호",
]

NOTE_CATEGORIES = ["진로", "학업", "돈", "연애", "가족", "건강", "인간관계", "취미", "가치관", "사건", "기타"]

_lock = threading.Lock()


class LifeProfileManager:
    PROPOSAL_TTL_SECONDS = 300.0
    APPROVE_WORDS = {
        "응", "어", "예", "네", "그래", "좋아", "기록해", "기록해줘", "저장해", "저장해줘",
        "반영해", "반영해줘", "확인", "ㅇㅇ", "ㅇㅋ", "ok", "yes", "y",
    }
    REJECT_WORDS = {
        "아니", "아니요", "괜찮아", "괜찮아요", "패스", "넘어가", "취소", "안 해", "안해",
        "기록하지 마", "기록하지마", "저장하지 마", "저장하지마", "ㄴㄴ", "no", "n",
    }

    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._pending_proposals: Dict[str, Dict[str, Any]] = {}

    # ---------- 파일 입출력 ----------
    def load(self) -> Dict[str, Any]:
        if not PROFILE_FILE.exists():
            return {}
        try:
            with open(PROFILE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[LifeProfile Warning] 마스터 프로필 로드 실패: {e}")
            return {}

    def save(self, data: Dict[str, Any]):
        data.setdefault("meta", {})["updated_at"] = datetime.now().strftime("%Y-%m-%d")
        tmp = PROFILE_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        tmp.replace(PROFILE_FILE)

    # ---------- 시기별 운세 ----------
    def get_period_guidance(self, now: Optional[datetime] = None) -> str:
        """현재 날짜에 해당하는 운세 흐름을 반환 (정미년은 2027-02-04 입춘부터 적용)"""
        data = self.load()
        now = now or datetime.now()
        monthly = data.get("fortune_2027_monthly", {})
        timeline = data.get("timeline", {})

        if now.year == 2027:
            key = f"{now.month:02d}"
            text = monthly.get(key, "")
            nxt = monthly.get(f"{now.month + 1:02d}", "") if now.month < 12 else ""
            out = f"2027년 {now.month}월: {text}"
            if nxt:
                out += f"\n  (다음 달 {now.month + 1}월 예고: {nxt})"
            return out
        if now.year == 2026:
            out = f"2026년: {timeline.get('2026', '')}"
            if now.month >= 11:
                out += f"\n  (다가오는 2027년 1월 준비: {monthly.get('01', '')})"
            return out
        if str(now.year) in timeline:
            return f"{now.year}년: {timeline[str(now.year)]}"
        return ""

    # ---------- 만료된 단기 기록 자동 정리 ----------
    def prune_expired_notes(self, today_str: Optional[str] = None) -> int:
        """expires_at(YYYY-MM-DD)이 오늘 날짜 이하인 단기 기록을 자동 삭제"""
        today_str = today_str or datetime.now().strftime("%Y-%m-%d")
        with _lock:
            data = self.load()
            notes = data.get("life_notes", [])
            if not notes:
                return 0
            kept = []
            removed = 0
            for n in notes:
                exp = n.get("expires_at")
                if exp and isinstance(exp, str) and len(exp) == 10 and today_str >= exp:
                    removed += 1
                else:
                    kept.append(n)
            if removed > 0:
                data["life_notes"] = kept
                self.save(data)
                print(f"[LifeProfile] 만료된 단기 기록 {removed}건 자동 정리 완료")
            return removed

    # ---------- 매 대화 주입용 핵심 요약 ----------
    def build_core_context(self) -> str:
        self.prune_expired_notes()
        data = self.load()
        if not data:
            return ""

        ident = data.get("identity", {})
        nature = data.get("core_nature", {})
        elements = data.get("five_elements", {})
        playbook = data.get("advice_playbook", [])
        notes = data.get("life_notes", [])

        from core.config import settings
        lines = [
            f"[{settings.USER_CALL_NAME} 마스터 프로필 — 핵심 요약]",
            f"- 기본: {ident.get('birth', '')}, {ident.get('day_pillar', '')}",
            "- 현재 상황: " + " / ".join(ident.get("current_situation", [])),
            f"- 본질: {nature.get('one_line', '')}",
            "- 강점: " + "; ".join(nature.get("strengths", [])[:4]),
            "- 맹점: " + "; ".join(nature.get("blind_spots", [])[:6]),
            f"- 내면 욕구: {nature.get('inner_need', '')}",
            f"- 오행: {elements.get('structure', '')}",
            f"- 지금 시기 운세: {self.get_period_guidance()}",
            "- 상황별 조언 트리거: " + " | ".join(p.get("trigger", "") for p in playbook),
        ]

        if notes:
            recent = notes[-8:]
            lines.append("- 최근 개인 기록(life_notes):")
            for n in recent:
                exp = f" ~{n['expires_at']}만료" if n.get("expires_at") else ""
                lines.append(f"  * [{n.get('date', '')}·{n.get('category', '')}{exp}] {n.get('note', '')}")

        lines.append(
            "- 상세 내용(분야별 사주 풀이, 2027 월별 운세, 조언 플레이북 전문, 피루의 비판적 검토)은 "
            "'life_codex' 도구의 action='lookup'으로 조회하십시오."
        )
        return "\n".join(lines)

    # ---------- 상세 조회 ----------
    def lookup(self, topic: str = "all") -> Dict[str, Any]:
        self.prune_expired_notes()
        data = self.load()
        topic = (topic or "all").strip().lower()
        domains = data.get("domains", {})
        mapping = {
            "career": {"career": domains.get("career"), "graduate_school_plan": domains.get("graduate_school_plan")},
            "graduate_school": {"graduate_school_plan": domains.get("graduate_school_plan")},
            "money": {"money": domains.get("money")},
            "relationships": {"relationships": domains.get("relationships")},
            "health": {"health": domains.get("health")},
            "nature": {"core_nature": data.get("core_nature"), "five_elements": data.get("five_elements")},
            "timeline": {"timeline": data.get("timeline")},
            "fortune_2027": {"fortune_2027_monthly": data.get("fortune_2027_monthly")},
            "playbook": {"advice_playbook": data.get("advice_playbook")},
            "review": {"piru_critical_review": data.get("piru_critical_review")},
            "notes": {"life_notes": data.get("life_notes", [])},
            "identity": {"identity": data.get("identity")},
        }
        if topic in mapping:
            return mapping[topic]
        # all: 전체 반환 (meta 제외)
        return {k: v for k, v in data.items() if k != "meta"}

    # ---------- 개인 기록 추가 ----------
    def is_sensitive(self, text: str) -> bool:
        low = text.lower()
        return any(p in low for p in SENSITIVE_PATTERNS)

    def add_life_note(
        self,
        category: str,
        note: str,
        source: str = "conversation",
        expires_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        note = (note or "").strip()
        if not note:
            return {"status": "error", "message": "기록할 내용이 비어 있습니다."}
        if self.is_sensitive(note):
            return {"status": "rejected", "message": "주민번호·계좌·비밀번호 등 민감 식별 정보는 마스터 프로필에 저장하지 않습니다."}
        if category not in NOTE_CATEGORIES:
            category = "기타"

        clean_exp = None
        if expires_at and isinstance(expires_at, str):
            try:
                datetime.strptime(expires_at.strip(), "%Y-%m-%d")
                clean_exp = expires_at.strip()
            except ValueError:
                clean_exp = None

        with _lock:
            data = self.load()
            notes: List[Dict[str, Any]] = data.setdefault("life_notes", [])
            # 동일 내용 중복 방지
            if any(n.get("note") == note for n in notes):
                return {"status": "duplicate", "message": "이미 기록된 내용입니다."}
            notes.append({
                "date": datetime.now().strftime("%Y-%m-%d"),
                "category": category,
                "note": note,
                "source": source,
                "expires_at": clean_exp,
            })
            self.save(data)
        print(f"[LifeProfile] 개인 기록 추가: [{category}] {note}" + (f" (만료: {clean_exp})" if clean_exp else ""))
        return {"status": "success", "message": f"마스터 프로필에 [{category}] 기록을 추가했습니다."}

    def delete_life_note(self, keyword: str) -> Dict[str, Any]:
        keyword = (keyword or "").strip()
        if not keyword:
            return {"status": "error", "message": "삭제할 기록의 키워드가 필요합니다."}
        with _lock:
            data = self.load()
            notes = data.get("life_notes", [])
            kept = [n for n in notes if keyword not in n.get("note", "")]
            removed = len(notes) - len(kept)
            if removed == 0:
                return {"status": "not_found", "message": f"'{keyword}'가 포함된 기록이 없습니다."}
            data["life_notes"] = kept
            self.save(data)
        return {"status": "success", "message": f"'{keyword}' 관련 기록 {removed}건을 삭제했습니다."}

    # ---------- 능동 마스터 프로필 업데이트 제안 (Consent-Driven Proposal) ----------
    def stage_proposal(
        self,
        session_id: str,
        category: str,
        note: str,
        expires_at: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """새로 파악한 목표·습관·선호를 바로 덮어쓰지 않고 사용자 승인 대기열에 등록합니다."""
        clean_note = (note or "").strip()
        if not clean_note or self.is_sensitive(clean_note):
            return None
        cat = category if category in NOTE_CATEGORIES else "기타"

        # 이미 비슷한 기록이 있으면 제안하지 않음
        existing_notes = self.load().get("life_notes", [])
        low_note = clean_note.lower()
        if any(low_note == str(n.get("note", "")).strip().lower() or low_note in str(n.get("note", "")).lower() for n in existing_notes):
            return None

        proposal = {
            "category": cat,
            "note": clean_note,
            "expires_at": expires_at,
            "created_at": time.time(),
        }
        self._pending_proposals[session_id or "default"] = proposal
        return proposal

    def handle_proposal_reply(self, session_id: str, user_message: str) -> Tuple[bool, str]:
        """대기 중인 마스터 프로필 업데이트 제안에 대한 승인/거절 응답을 처리합니다."""
        key = session_id or "default"
        proposal = self._pending_proposals.get(key)
        if not proposal:
            return False, ""
        if time.time() - float(proposal.get("created_at", 0)) > self.PROPOSAL_TTL_SECONDS:
            self._pending_proposals.pop(key, None)
            return False, ""

        normalized = (user_message or "").strip().lower().rstrip(".!?~")
        if normalized in self.APPROVE_WORDS:
            self._pending_proposals.pop(key, None)
            res = self.add_life_note(
                category=proposal["category"],
                note=proposal["note"],
                source="confirmed",
                expires_at=proposal.get("expires_at"),
            )
            if res.get("status") == "success":
                from core.config import settings
                return True, f"✅ {settings.USER_CALL_NAME}, 마스터 프로필(**[{proposal['category']}]**)에 기록했습니다:\n> {proposal['note']}"
            from core.config import settings
            return True, f"{settings.USER_CALL_NAME}, {res.get('message', '프로필 처리를 완료했습니다.')}"

        if normalized in self.REJECT_WORDS:
            self._pending_proposals.pop(key, None)
            from core.config import settings
            return True, f"알겠습니다, {settings.USER_CALL_NAME}. 해당 내용은 마스터 프로필에 기록하지 않고 넘어가겠습니다."

        # 다른 주제로 대화를 이어가면 제안을 조용히 해제하고 정상 응답 진행
        self._pending_proposals.pop(key, None)
        return False, ""


life_profile = LifeProfileManager()

