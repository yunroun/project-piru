"""
tools/plugins/finance_ledger_tool.py
[Track 1] 영수증 사진 OCR · 결제 알림 파싱 가계부 & 과소비·충동소비 경고 도구
- 영수증 사진(웹 📎 첨부 또는 로컬 경로)과 결제 문자/텍스트에서 금액·가맹점·카테고리를 자동 추출해
  data/expenses.json에 기록합니다.
- 월간 예산 대비 사용률(80% 주의 / 100% 초과) 및 충동소비(고액 비필수 지출) 경고를 자동 제공합니다.
"""

import asyncio
import calendar
import json
import re
import threading
from datetime import datetime, date
from pathlib import Path
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from core.config import settings
from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
EXPENSES_FILE = PROJECT_ROOT / "data" / "expenses.json"
SUBSCRIPTIONS_FILE = PROJECT_ROOT / "data" / "subscriptions.json"
DEFAULT_MONTHLY_BUDGET = 600000

EXPENSE_CATEGORIES = (
    "식비", "카페/간식", "교통", "쇼핑/의류", "구독/고정비",
    "학습/도서", "여가/게임", "생활/의료", "기타",
)

CATEGORY_HINTS: Dict[str, tuple] = {
    "카페/간식": ("스타벅스", "메가커피", "컴포즈", "이디야", "투썸", "빽다방", "카페", "커피", "베이커리", "빵", "디저트", "편의점", "gs25", "cu", "세븐일레븐"),
    "식비": ("배달의민족", "쿠팡이츠", "요기요", "식당", "김밥", "국밥", "치킨", "피자", "버거", "맥도날드", "점심", "저녁", "아침", "밥", "라면"),
    "교통": ("티머니", "카카오t", "택시", "지하철", "버스", "코레일", "ktx", "주유", "교통"),
    "쇼핑/의류": ("쿠팡", "무신사", "올리브영", "다이소", "네이버페이", "옷", "신발", "쇼핑", "백화점"),
    "구독/고정비": ("넷플릭스", "유튜브 프리미엄", "멜론", "통신비", "월세", "관리비", "구독", "보험", "gpt", "클라우드"),
    "학습/도서": ("교보문고", "알라딘", "예스24", "인프런", "패스트캠퍼스", "책", "강의", "시험", "응시료", "자격증"),
    "여가/게임": ("스팀", "steam", "닌텐도", "cgv", "메가박스", "롯데시네마", "영화", "게임", "노래방", "피시방"),
    "생활/의료": ("약국", "병원", "의원", "치과", "마트", "이마트", "홈플러스", "미용실", "세탁"),
}

DISCRETIONARY_CATEGORIES = {"쇼핑/의류", "여가/게임", "카페/간식"}
_exp_lock = threading.Lock()


def _load_ledger(file_path: Path = EXPENSES_FILE) -> Dict[str, Any]:
    if not file_path.exists():
        return {"monthly_budget": DEFAULT_MONTHLY_BUDGET, "entries": []}
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("monthly_budget", DEFAULT_MONTHLY_BUDGET)
            data.setdefault("entries", [])
            return data
    except Exception:
        pass
    return {"monthly_budget": DEFAULT_MONTHLY_BUDGET, "entries": []}


def _save_ledger(data: Dict[str, Any], file_path: Path = EXPENSES_FILE) -> None:
    with _exp_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


def _load_subscriptions(file_path: Path = SUBSCRIPTIONS_FILE) -> List[Dict[str, Any]]:
    if not file_path.exists():
        return []
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_subscriptions(subs: List[Dict[str, Any]], file_path: Path = SUBSCRIPTIONS_FILE) -> None:
    with _exp_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(subs, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


def days_until_billing_day(billing_day: int, today: Optional[date] = None) -> int:
    """매월 billing_day(1~31)까지 남은 일수(0=오늘, 1~3=D-1~D-3)를 계산합니다."""
    today = today or datetime.now().date()
    bday = max(1, min(int(billing_day), 31))
    last_this = calendar.monthrange(today.year, today.month)[1]
    this_bill = date(today.year, today.month, min(bday, last_this))
    if this_bill >= today:
        return (this_bill - today).days
    ny = today.year + (1 if today.month == 12 else 0)
    nm = 1 if today.month == 12 else today.month + 1
    last_next = calendar.monthrange(ny, nm)[1]
    next_bill = date(ny, nm, min(bday, last_next))
    return (next_bill - today).days


def get_upcoming_subscriptions(
    within_days: int = 3,
    today: Optional[date] = None,
    file_path: Path = SUBSCRIPTIONS_FILE,
) -> List[Dict[str, Any]]:
    subs = _load_subscriptions(file_path)
    upcoming: List[Dict[str, Any]] = []
    for s in subs:
        if not s.get("active", True):
            continue
        d_left = days_until_billing_day(int(s.get("billing_day") or 1), today=today)
        if 0 <= d_left <= within_days:
            item = dict(s)
            item["days_left"] = d_left
            upcoming.append(item)
    upcoming.sort(key=lambda x: x["days_left"])
    return upcoming


def infer_category(text: str, explicit: str = "") -> str:
    if explicit in EXPENSE_CATEGORIES:
        return explicit
    low = (text or "").lower()
    for cat, kws in CATEGORY_HINTS.items():
        if any(kw in low for kw in kws):
            return cat
    return "기타"


def parse_payment_text(raw_text: str) -> Dict[str, Any]:
    """결제 문자/자연어 텍스트에서 금액(원)·가맹점·카테고리를 추출합니다."""
    text = (raw_text or "").strip()
    amount = 0

    # 예: "3만 5천원", "2만원", "12,500원", "4500원"
    m_man = re.search(r"(\d+)\s*만\s*(?:(\d+)\s*천)?\s*원?", text)
    m_won = re.search(r"(\d{1,3}(?:,\d{3})+|\d{3,8})\s*원", text)
    if m_won:
        amount = int(m_won.group(1).replace(",", ""))
    elif m_man:
        amount = int(m_man.group(1)) * 10000 + (int(m_man.group(2)) * 1000 if m_man.group(2) else 0)

    # 가맹점 후보 추출 (불필요한 결제 문구 제거)
    cleaned = re.sub(r"\[[^\]]+\]", " ", text)
    cleaned = re.sub(r"\d{1,3}(?:,\d{3})+\s*원|\d+\s*만?\s*\d*천?\s*원", " ", cleaned)
    for noise in ("승인", "결제", "일시불", "체크", "신용", "카드", "할부", "사용", "지출", "가계부", "기록해줘", "추가해줘", "썼어"):
        cleaned = cleaned.replace(noise, " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    merchant = cleaned[:30] if cleaned else "일반 지출"
    category = infer_category(f"{text} {merchant}")
    return {"amount": amount, "merchant": merchant, "category": category}


def ocr_receipt_bytes_sync(raw_bytes: bytes, mime_type: str = "image/jpeg") -> Dict[str, Any]:
    """영수증 이미지 바이트를 Gemini Vision으로 OCR 파싱해 JSON으로 반환합니다."""
    api_key = (settings.GEMINI_API_KEY or "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise RuntimeError("GEMINI_API_KEY가 설정되어 있지 않습니다.")
    client = genai.Client(api_key=api_key)
    cats = ", ".join(EXPENSE_CATEGORIES)
    prompt = (
        "이 영수증/결제 화면 이미지를 OCR로 읽고 반드시 아래 JSON 형식으로만 반환하십시오:\n"
        "{\n"
        '  "date": "YYYY-MM-DD (영수증에 없으면 빈 문자열)",\n'
        '  "merchant": "가맹점/상호명",\n'
        '  "amount": 총결제금액_정수(숫자만),\n'
        f'  "category": "({cats} 중 가장 알맞은 1개)",\n'
        '  "memo": "주요 품목 1줄 요약"\n'
        "}"
    )
    models = [settings.DEFAULT_MODEL, "gemini-flash-latest", "gemini-3.1-flash-lite"]
    last_err = None
    for m in dict.fromkeys(models):
        try:
            resp = client.models.generate_content(
                model=m,
                contents=[types.Part.from_bytes(data=raw_bytes, mime_type=mime_type), prompt],
                config=types.GenerateContentConfig(temperature=0.1),
            )
            if resp and resp.text:
                match = re.search(r"\{.*\}", resp.text, re.DOTALL)
                if match:
                    parsed = json.loads(match.group(0))
                    return {
                        "date": str(parsed.get("date") or "").strip(),
                        "merchant": str(parsed.get("merchant") or "영수증 지출").strip(),
                        "amount": int(str(parsed.get("amount") or 0).replace(",", "")),
                        "category": infer_category(str(parsed.get("merchant") or ""), str(parsed.get("category") or "")),
                        "memo": str(parsed.get("memo") or "").strip(),
                    }
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"영수증 OCR 분석 실패: {last_err}")


def record_expense_entry(
    amount: int,
    merchant: str,
    category: str = "",
    date_str: str = "",
    memo: str = "",
    is_impulse: bool = False,
    file_path: Path = EXPENSES_FILE,
) -> Dict[str, Any]:
    now = datetime.now()
    clean_date = date_str if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str or "") else now.strftime("%Y-%m-%d")
    final_cat = infer_category(f"{merchant} {memo}", category)
    ledger = _load_ledger(file_path)
    entries = ledger["entries"]

    auto_impulse = is_impulse or (final_cat in DISCRETIONARY_CATEGORIES and amount >= 50000)
    entry = {
        "id": f"exp_{now.strftime('%Y%m%d_%H%M%S')}_{len(entries) + 1}",
        "date": clean_date,
        "amount": int(amount),
        "merchant": (merchant or "일반 지출").strip(),
        "category": final_cat,
        "memo": (memo or "").strip(),
        "is_impulse": bool(auto_impulse),
        "created_at": now.strftime("%Y-%m-%d %H:%M"),
    }
    entries.append(entry)
    _save_ledger(ledger, file_path)

    ym = clean_date[:7]
    month_total = sum(int(e.get("amount") or 0) for e in entries if str(e.get("date", "")).startswith(ym))
    budget = int(ledger.get("monthly_budget") or DEFAULT_MONTHLY_BUDGET)
    pct = round((month_total / budget) * 100.0, 1) if budget > 0 else 0.0

    warnings: List[str] = []
    if pct >= 100.0:
        warnings.append(f"🚨 이번 달({ym}) 예산({budget:,}원)을 초과했습니다! (현재 {month_total:,}원 · {pct}%)")
    elif pct >= 80.0:
        warnings.append(f"⚠️ 이번 달({ym}) 예산의 {pct}%를 사용했습니다. (남은 예산: {max(0, budget - month_total):,}원)")
    if auto_impulse:
        warnings.append(f"💸 비필수/고액 소비({final_cat} {amount:,}원)로 감지되었습니다. 충동·체면 소비가 아닌지 한 번 점검해 보세요.")

    return {
        "status": "success",
        "entry": entry,
        "month": ym,
        "month_total": month_total,
        "monthly_budget": budget,
        "budget_percent": pct,
        "warnings": warnings,
        "message": (
            f"가계부에 기록했습니다: [{final_cat}] {entry['merchant']} {amount:,}원 "
            f"(이번 달 누적 {month_total:,}원 / 예산 {budget:,}원 · {pct}%)"
        ),
    }


class FinanceLedgerTool(BaseTool):
    def __init__(self, file_path: Path = EXPENSES_FILE, subs_file: Path = SUBSCRIPTIONS_FILE):
        super().__init__()
        self.file_path = file_path
        self.subs_file = subs_file

    @property
    def name(self) -> str:
        return "expense_ledger"

    @property
    def description(self) -> str:
        return (
            "영수증 사진 OCR · 결제 문자 파싱 가계부, 월간 예산·과소비 경고 및 구독/고정 지출 갱신 알리미 도구. "
            "지출 기록(add), 영수증 OCR 기록(parse_receipt_image), 월간 요약(summary), 월 예산 설정(set_budget), 삭제(delete), "
            "정기 구독 등록(add_subscription), 구독 목록·고정비 점검 리포트(list_subscriptions), 구독 해지/삭제(delete_subscription)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "add", "parse_receipt_image", "summary", "set_budget", "delete",
                        "add_subscription", "list_subscriptions", "delete_subscription",
                    ],
                    "description": "가계부/구독 관리 작업",
                },
                "amount": {"type": "integer", "description": "지출 금액, 구독 월 요금 또는 월간 예산 (원 단위 정수)"},
                "merchant": {"type": "string", "description": "가맹점, 지출 항목명 또는 구독 서비스명 (예: '유튜브 프리미엄', '넷플릭스')"},
                "billing_day": {"type": "integer", "description": "add_subscription 시 매월 결제일 (1~31)"},
                "cycle": {"type": "string", "enum": ["monthly", "yearly"], "description": "구독 결제 주기 (기본 'monthly')"},
                "category": {"type": "string", "description": "카테고리 (식비, 카페/간식, 교통, 쇼핑/의류, 구독/고정비, 학습/도서, 여가/게임, 생활/의료, 기타)"},
                "payment_text": {"type": "string", "description": "결제 승인 문자 또는 자연어 지출 문장 원문"},
                "file_path": {"type": "string", "description": "action='parse_receipt_image'일 때 영수증 이미지 경로"},
                "month": {"type": "string", "description": "action='summary'일 때 조회할 월 'YYYY-MM' (기본 이번 달)"},
                "memo": {"type": "string", "description": "추가 메모"},
                "is_impulse": {"type": "boolean", "description": "충동소비 여부 표시"},
                "entry_id": {"type": "string", "description": "delete / delete_subscription 시 삭제할 기록 ID"},
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "summary").strip().lower()

        if action == "add":
            payment_text = str(kwargs.get("payment_text") or "").strip()
            parsed = parse_payment_text(payment_text) if payment_text else {}
            amount = int(kwargs.get("amount") or parsed.get("amount") or 0)
            merchant = str(kwargs.get("merchant") or parsed.get("merchant") or "").strip()
            category = str(kwargs.get("category") or parsed.get("category") or "").strip()
            memo = str(kwargs.get("memo") or "").strip()
            is_impulse = bool(kwargs.get("is_impulse", False))
            if amount <= 0:
                return {"status": "error", "message": "지출 금액(원)을 확인할 수 없습니다. 금액을 함께 알려주세요."}
            return record_expense_entry(
                amount=amount,
                merchant=merchant or "일반 지출",
                category=category,
                memo=memo,
                is_impulse=is_impulse,
                file_path=self.file_path,
            )

        if action == "parse_receipt_image":
            fpath = Path(str(kwargs.get("file_path") or "").strip().strip('"'))
            if not fpath.exists() or not fpath.is_file():
                return {"status": "error", "message": f"영수증 이미지 파일을 찾을 수 없습니다: {fpath}"}
            mime = "image/png" if fpath.suffix.lower() == ".png" else "image/jpeg"
            try:
                parsed = await asyncio.to_thread(ocr_receipt_bytes_sync, fpath.read_bytes(), mime)
            except Exception as e:
                return {"status": "error", "message": str(e)}
            if int(parsed.get("amount") or 0) <= 0:
                return {"status": "error", "message": f"영수증에서 결제 금액을 인식하지 못했습니다: {parsed}"}
            return record_expense_entry(
                amount=parsed["amount"],
                merchant=parsed["merchant"],
                category=parsed["category"],
                date_str=parsed.get("date", ""),
                memo=parsed.get("memo", ""),
                file_path=self.file_path,
            )

        if action == "set_budget":
            budget = int(kwargs.get("amount") or 0)
            if budget <= 0:
                return {"status": "error", "message": "월간 예산 금액(원)을 양수로 입력해 주세요."}
            ledger = _load_ledger(self.file_path)
            ledger["monthly_budget"] = budget
            _save_ledger(ledger, self.file_path)
            return {"status": "success", "monthly_budget": budget, "message": f"월간 가계부 예산을 {budget:,}원으로 설정했습니다."}

        if action == "delete":
            eid = str(kwargs.get("entry_id") or "").strip()
            ledger = _load_ledger(self.file_path)
            before = len(ledger["entries"])
            ledger["entries"] = [e for e in ledger["entries"] if e.get("id") != eid]
            if len(ledger["entries"]) == before:
                return {"status": "not_found", "message": f"지출 기록 '{eid}'를 찾지 못했습니다."}
            _save_ledger(ledger, self.file_path)
            return {"status": "success", "message": f"지출 기록 '{eid}'를 삭제했습니다."}

        if action == "summary":
            ym = str(kwargs.get("month") or datetime.now().strftime("%Y-%m")).strip()
            ledger = _load_ledger(self.file_path)
            budget = int(ledger.get("monthly_budget") or DEFAULT_MONTHLY_BUDGET)
            items = [e for e in ledger["entries"] if str(e.get("date", "")).startswith(ym)]
            total = sum(int(e.get("amount") or 0) for e in items)
            by_cat: Dict[str, int] = {}
            impulse_total = 0
            for e in items:
                c = e.get("category") or "기타"
                amt = int(e.get("amount") or 0)
                by_cat[c] = by_cat.get(c, 0) + amt
                if e.get("is_impulse"):
                    impulse_total += amt
            sorted_cats = dict(sorted(by_cat.items(), key=lambda x: x[1], reverse=True))
            pct = round((total / budget) * 100.0, 1) if budget > 0 else 0.0
            return {
                "status": "success",
                "month": ym,
                "count": len(items),
                "total_spent": total,
                "monthly_budget": budget,
                "remaining_budget": budget - total,
                "budget_percent": pct,
                "impulse_total": impulse_total,
                "by_category": sorted_cats,
                "recent_entries": items[-8:],
            }

        if action == "add_subscription":
            name = str(kwargs.get("merchant") or kwargs.get("name") or "").strip()
            amount = int(kwargs.get("amount") or 0)
            billing_day = max(1, min(int(kwargs.get("billing_day") or datetime.now().day), 31))
            cycle = str(kwargs.get("cycle") or "monthly").strip().lower()
            memo = str(kwargs.get("memo") or "").strip()
            if not name or amount <= 0:
                return {"status": "error", "message": "구독 서비스명(merchant)과 요금(amount)을 모두 입력해 주세요."}
            subs = _load_subscriptions(self.subs_file)
            now = datetime.now()
            item = {
                "id": f"sub_{now.strftime('%Y%m%d_%H%M%S')}_{len(subs) + 1}",
                "name": name,
                "amount": amount,
                "billing_day": billing_day,
                "cycle": cycle,
                "memo": memo,
                "active": True,
                "created_at": now.strftime("%Y-%m-%d"),
            }
            subs.append(item)
            _save_subscriptions(subs, self.subs_file)
            d_left = days_until_billing_day(billing_day)
            return {
                "status": "success",
                "subscription": item,
                "days_left": d_left,
                "message": (
                    f"정기 구독 '{name}'({amount:,}원 · 매월 {billing_day}일 결제 · 다음 결제 D-{d_left})을 등록했습니다. "
                    f"결제 3일 전에 자동으로 리마인드해 드리겠습니다."
                ),
            }

        if action == "list_subscriptions":
            subs = [s for s in _load_subscriptions(self.subs_file) if s.get("active", True)]
            enriched = []
            monthly_total = 0
            for s in subs:
                d_left = days_until_billing_day(int(s.get("billing_day") or 1))
                amt = int(s.get("amount") or 0)
                monthly_eq = amt // 12 if s.get("cycle") == "yearly" else amt
                monthly_total += monthly_eq
                copy_s = dict(s)
                copy_s["days_left"] = d_left
                enriched.append(copy_s)
            enriched.sort(key=lambda x: x["days_left"])
            due_soon = [s for s in enriched if s["days_left"] <= 3]
            return {
                "status": "success",
                "count": len(enriched),
                "monthly_fixed_total": monthly_total,
                "yearly_fixed_total": monthly_total * 12,
                "due_within_3days": due_soon,
                "subscriptions": enriched,
            }

        if action == "delete_subscription":
            key = str(kwargs.get("entry_id") or kwargs.get("merchant") or kwargs.get("name") or "").strip().lower()
            if not key:
                return {"status": "error", "message": "삭제할 구독 ID 또는 서비스명을 알려주세요."}
            subs = _load_subscriptions(self.subs_file)
            kept = [s for s in subs if key != str(s.get("id", "")).lower() and key not in str(s.get("name", "")).lower()]
            if len(kept) == len(subs):
                return {"status": "not_found", "message": f"'{key}'에 해당하는 구독 항목을 찾지 못했습니다."}
            _save_subscriptions(kept, self.subs_file)
            return {"status": "success", "message": f"구독 항목 '{key}'을(를) 목록에서 삭제했습니다."}

        return {"status": "error", "message": f"지원하지 않는 가계부 작업입니다: {action}"}
