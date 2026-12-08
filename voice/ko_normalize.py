"""
voice/ko_normalize.py
TTS용 한국어 발음 정규화 (엔진 독립 순수 함수, 외부 의존성 없음)
- 숫자: 고유어 단위(개·시·명·살·번째 …)는 '두 개·세 시', 그 외는 한자어 '삼십 분·천이백 원'
- 시각 3:30 → '세 시 삼십 분', 75% → '칠십오 퍼센트', 3.5 → '삼 점 오'
- 영문 대문자 약어(2~5자): PDF → '피디에프'
- 호칭: 설정의 USER_CALL_NAME이 '이름님' 형태면 '이름 님'으로 띄어 발음을 안정화 (호칭 하드코딩 없음)
"""

from __future__ import annotations

import re

_SINO_DIGITS = "영일이삼사오육칠팔구"
_NATIVE_ONES = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
_NATIVE_TENS = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]
# 고유어 수사를 쓰는 단위 (1~99). 긴 단위를 먼저 검사
_NATIVE_UNITS = ("번째", "시간", "켤레", "가지", "마리", "개", "시", "명", "살", "번", "잔", "병", "권", "장", "대", "곳", "달", "통", "줄")
_UNIT_RE = "|".join(sorted(_NATIVE_UNITS + ("분", "초", "원", "년", "월", "일", "층", "도", "점", "주", "회", "킬로", "미터"), key=len, reverse=True))
_LETTERS = {
    "A": "에이", "B": "비", "C": "씨", "D": "디", "E": "이", "F": "에프", "G": "지", "H": "에이치", "I": "아이",
    "J": "제이", "K": "케이", "L": "엘", "M": "엠", "N": "엔", "O": "오", "P": "피", "Q": "큐", "R": "알",
    "S": "에스", "T": "티", "U": "유", "V": "브이", "W": "더블유", "X": "엑스", "Y": "와이", "Z": "지",
}


def sino_number(n: int) -> str:
    """한자어 수사 (0 → 영, 10000 → 만, 1200 → 천이백)"""
    if n == 0:
        return "영"
    parts = []
    for big, name in ((10**12, "조"), (10**8, "억"), (10**4, "만")):
        if n >= big:
            q, n = divmod(n, big)
            parts.append(("" if (q == 1 and name == "만") else sino_number(q)) + name)
    for unit, name in ((1000, "천"), (100, "백"), (10, "십")):
        if n >= unit:
            q, n = divmod(n, unit)
            parts.append(("" if q == 1 else _SINO_DIGITS[q]) + name)
    if n:
        parts.append(_SINO_DIGITS[n])
    return "".join(parts)


def native_number(n: int) -> str:
    """고유어 수관형사 (1~99, 범위 밖은 한자어). 20 → 스무, 21 → 스물한"""
    if not 1 <= n <= 99:
        return sino_number(n)
    tens, ones = divmod(n, 10)
    if ones == 0:
        return "스무" if tens == 2 else _NATIVE_TENS[tens]
    return _NATIVE_TENS[tens] + _NATIVE_ONES[ones]


def _number_with_unit(m: re.Match) -> str:
    raw, unit = m.group(1), m.group(2) or ""
    if "." in raw:
        whole, frac = raw.split(".", 1)
        spoken = sino_number(int(whole)) + " 점 " + " ".join(_SINO_DIGITS[int(c)] for c in frac)
        return spoken + (" " + unit if unit else "")
    n = int(raw.replace(",", ""))
    if unit == "월" and 1 <= n <= 12:  # 6월 → 유월, 10월 → 시월
        return {6: "유", 10: "시"}.get(n, sino_number(n)) + "월"
    if unit in _NATIVE_UNITS and 1 <= n <= 99:
        return native_number(n) + " " + unit
    return sino_number(n) + (" " + unit if unit else "")


def normalize_ko(text: str, call_name: str = "") -> str:
    if not text:
        return ""
    t = text
    t = re.sub(
        r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)",
        lambda m: f"{native_number(int(m.group(1)))} 시"
        + (f" {sino_number(int(m.group(2)))} 분" if int(m.group(2)) else ""),
        t,
    )
    t = re.sub(r"(\d+(?:\.\d+)?)\s*%", lambda m: _number_with_unit(re.match(r"(.+)()", m.group(1))) + " 퍼센트", t)
    t = re.sub(rf"(\d{{1,3}}(?:,\d{{3}})+|\d+(?:\.\d+)?)\s*({_UNIT_RE})?", _number_with_unit, t)
    t = re.sub(r"(?<![A-Za-z])([A-Z]{2,5})(?![A-Za-z])", lambda m: "".join(_LETTERS[c] for c in m.group(1)), t)
    cn = (call_name or "").strip()
    if cn.endswith("님") and len(cn) > 1:
        core = cn[:-1].strip()
        if core:
            t = re.sub(re.escape(core) + r"\s*님", core + " 님", t)
    return re.sub(r"[ \t]{2,}", " ", t).strip()
