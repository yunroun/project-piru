"""
tools/plugins/study_quiz_tool.py
[Track 1] 자격증·시험 오답노트 & 망각곡선 복습 퀴즈 (Spaced Repetition)
- 에빙하우스 망각곡선 주기(1일 → 3일 → 7일 → 14일 → 30일)에 따라 오답/암기 카드를 자동 스케줄링합니다.
- 정답을 맞히면 다음 복습 주기가 늘어나고, 틀리면 1일 주기로 리셋되어 완벽히 암기될 때까지 반복 출제합니다.
- 데이터는 data/study_cards.json에 원자적(.tmp -> replace)으로 로컬 보관합니다.
"""

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
STUDY_CARDS_FILE = PROJECT_ROOT / "data" / "study_cards.json"
REVIEW_INTERVALS_DAYS = [1, 3, 7, 14, 30]

_card_lock = threading.Lock()


def _load_cards(file_path: Path = STUDY_CARDS_FILE) -> List[Dict[str, Any]]:
    if not file_path.exists():
        return []
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_cards(cards: List[Dict[str, Any]], file_path: Path = STUDY_CARDS_FILE) -> None:
    with _card_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cards, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


def get_due_card_count(today_str: Optional[str] = None, file_path: Path = STUDY_CARDS_FILE) -> int:
    today = today_str or datetime.now().strftime("%Y-%m-%d")
    cards = _load_cards(file_path)
    return sum(1 for c in cards if str(c.get("next_review_date") or "9999-12-31") <= today)


class StudyQuizTool(BaseTool):
    def __init__(self, file_path: Path = STUDY_CARDS_FILE):
        super().__init__()
        self.file_path = file_path

    @property
    def name(self) -> str:
        return "study_quiz"

    @property
    def description(self) -> str:
        return (
            "자격증·시험 오답노트 및 에빙하우스 망각곡선(1·3·7·14·30일 주기) 복습 퀴즈 도구. "
            "오답/암기 카드 등록(add_card), 오늘 복습할 퀴즈 3문제 출제(get_due_quiz), "
            "퀴즈 정답/오답 채점 결과 반영 및 다음 복습일 자동 계산(record_result), "
            "전체 카드/통계 조회(list_cards), 카드 삭제(delete_card)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add_card", "get_due_quiz", "record_result", "list_cards", "delete_card"],
                    "description": "수행할 오답노트/퀴즈 작업",
                },
                "subject": {
                    "type": "string",
                    "description": "과목명 (예: '정보처리기사', '컴활', '딥러닝', 'AI', '영어')",
                },
                "question": {
                    "type": "string",
                    "description": "add_card 시 문제 또는 암기할 개념 질문",
                },
                "answer": {
                    "type": "string",
                    "description": "add_card 시 정답",
                },
                "explanation": {
                    "type": "string",
                    "description": "add_card 시 핵심 해설/암기 팁 (선택)",
                },
                "review_today": {
                    "type": "boolean",
                    "description": "add_card 시 오늘 바로 복습 대상에 포함할지 여부 (기본 false: 내일 +1일부터 출제)",
                },
                "card_id": {
                    "type": "string",
                    "description": "record_result 또는 delete_card 시 대상 카드 ID",
                },
                "is_correct": {
                    "type": "boolean",
                    "description": "record_result 시 사용자가 정답을 맞혔는지 여부 (true=다음 주기로 승급, false=1일 주기로 리셋)",
                },
                "limit": {
                    "type": "integer",
                    "description": "get_due_quiz(기본 3) 또는 list_cards(기본 15) 최대 개수",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "get_due_quiz").strip().lower()
        today = datetime.now()
        today_str = today.strftime("%Y-%m-%d")

        if action == "add_card":
            subject = str(kwargs.get("subject") or "일반").strip()
            question = str(kwargs.get("question") or "").strip()
            answer = str(kwargs.get("answer") or "").strip()
            explanation = str(kwargs.get("explanation") or "").strip()
            review_today = bool(kwargs.get("review_today", False))

            if not question or not answer:
                return {"status": "error", "message": "오답 카드 등록에는 문제(question)와 정답(answer)이 모두 필요합니다."}

            cards = _load_cards(self.file_path)
            next_date = today_str if review_today else (today + timedelta(days=REVIEW_INTERVALS_DAYS[0])).strftime("%Y-%m-%d")
            card = {
                "id": f"card_{today.strftime('%Y%m%d_%H%M%S')}_{len(cards) + 1}",
                "subject": subject,
                "question": question,
                "answer": answer,
                "explanation": explanation,
                "stage": 0,
                "next_review_date": next_date,
                "correct_count": 0,
                "wrong_count": 0,
                "created_at": today.strftime("%Y-%m-%d %H:%M"),
            }
            cards.append(card)
            _save_cards(cards, self.file_path)
            return {
                "status": "success",
                "card": card,
                "message": (
                    f"[{subject}] 오답노트 카드를 등록했습니다. "
                    f"(다음 복습 예정일: {next_date} · 망각곡선 1→3→7→14→30일 주기 적용)"
                ),
            }

        if action == "get_due_quiz":
            subject_filter = str(kwargs.get("subject") or "").strip().lower()
            limit = max(1, min(int(kwargs.get("limit") or 3), 10))
            cards = _load_cards(self.file_path)

            due = [
                c for c in cards
                if str(c.get("next_review_date") or "9999-12-31") <= today_str
                and (not subject_filter or subject_filter in str(c.get("subject", "")).lower())
            ]
            due.sort(key=lambda c: (c.get("next_review_date", ""), c.get("stage", 0)))

            if not due:
                # 오늘 도래한 카드가 없으면 전체 카드 중 가장 빠른 복습 예정일 안내
                filtered_all = [
                    c for c in cards
                    if not subject_filter or subject_filter in str(c.get("subject", "")).lower()
                ]
                if not filtered_all:
                    return {
                        "status": "empty",
                        "due_count": 0,
                        "cards": [],
                        "message": "아직 등록된 오답노트 카드가 없습니다. '오답노트에 [과목] 문제/정답 저장해줘'로 첫 카드를 추가해 보세요.",
                    }
                next_up = min(c.get("next_review_date", "") for c in filtered_all)
                return {
                    "status": "all_caught_up",
                    "due_count": 0,
                    "total_cards": len(filtered_all),
                    "next_review_date": next_up,
                    "cards": [],
                    "message": f"오늘 복습할 카드는 모두 완료했습니다! (전체 {len(filtered_all)}장 중 다음 복습 예정일: {next_up})",
                }

            selected = due[:limit]
            return {
                "status": "success",
                "due_count": len(due),
                "returned": len(selected),
                "cards": selected,
                "instruction": "사용자에게 문제를 출제할 때는 정답(answer)과 해설(explanation)을 먼저 노출하지 말고 문제만 깔끔하게 제시하십시오. 사용자가 답하면 채점 후 record_result를 호출하십시오.",
            }

        if action == "record_result":
            card_id = str(kwargs.get("card_id") or "").strip()
            if "is_correct" not in kwargs:
                return {"status": "error", "message": "정답 여부(is_correct: true/false)를 지정해 주세요."}
            is_correct = bool(kwargs.get("is_correct"))
            cards = _load_cards(self.file_path)
            target = next((c for c in cards if c.get("id") == card_id), None)
            if not target:
                return {"status": "error", "message": f"카드 ID '{card_id}'를 찾지 못했습니다."}

            prev_stage = int(target.get("stage") or 0)
            if is_correct:
                new_stage = min(prev_stage + 1, len(REVIEW_INTERVALS_DAYS) - 1)
                days = REVIEW_INTERVALS_DAYS[new_stage]
                target["correct_count"] = int(target.get("correct_count") or 0) + 1
                verdict = f"정답! 복습 단계가 {prev_stage} → {new_stage}단계로 승급되어 {days}일 뒤({(today + timedelta(days=days)).strftime('%Y-%m-%d')})에 다시 복습합니다."
            else:
                new_stage = 0
                days = REVIEW_INTERVALS_DAYS[0]
                target["wrong_count"] = int(target.get("wrong_count") or 0) + 1
                verdict = f"오답 기록됨. 망각곡선 1단계(내일, {(today + timedelta(days=days)).strftime('%Y-%m-%d')})로 리셋해 다시 출제하겠습니다."

            target["stage"] = new_stage
            target["next_review_date"] = (today + timedelta(days=days)).strftime("%Y-%m-%d")
            _save_cards(cards, self.file_path)
            return {
                "status": "success",
                "card_id": card_id,
                "new_stage": new_stage,
                "next_review_date": target["next_review_date"],
                "answer": target.get("answer"),
                "explanation": target.get("explanation"),
                "message": verdict,
            }

        if action == "list_cards":
            subject_filter = str(kwargs.get("subject") or "").strip().lower()
            limit = max(1, min(int(kwargs.get("limit") or 15), 50))
            cards = _load_cards(self.file_path)
            filtered = [
                c for c in cards
                if not subject_filter or subject_filter in str(c.get("subject", "")).lower()
            ]
            due_cnt = sum(1 for c in filtered if str(c.get("next_review_date") or "9999-12-31") <= today_str)
            mastered_cnt = sum(1 for c in filtered if int(c.get("stage") or 0) >= len(REVIEW_INTERVALS_DAYS) - 1)
            subjects = sorted({str(c.get("subject", "일반")) for c in cards})
            return {
                "status": "success",
                "total": len(filtered),
                "due_today": due_cnt,
                "mastered": mastered_cnt,
                "subjects": subjects,
                "cards": filtered[:limit],
            }

        if action == "delete_card":
            card_id = str(kwargs.get("card_id") or "").strip()
            if not card_id:
                return {"status": "error", "message": "삭제할 카드 ID(card_id)를 지정해 주세요."}
            cards = _load_cards(self.file_path)
            kept = [c for c in cards if c.get("id") != card_id]
            if len(kept) == len(cards):
                return {"status": "not_found", "message": f"카드 ID '{card_id}'를 찾지 못했습니다."}
            _save_cards(kept, self.file_path)
            return {"status": "success", "message": f"오답노트 카드 '{card_id}'를 삭제했습니다."}

        return {"status": "error", "message": f"지원하지 않는 오답노트/퀴즈 작업입니다: {action}"}
