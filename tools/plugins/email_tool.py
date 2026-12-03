"""
tools/plugins/email_tool.py
[Track 1] 다중 계정 통합 이메일 비서 도구 (Gmail 여러 계정 + 네이버 메일 + 기타 IMAP/SMTP)
- 표준 IMAP(조회/검색/본문 읽기) 및 SMTP(발송) 프로토콜로 네이버·다중 Gmail·다음·아웃룩을 통합 지원합니다.
- 조회 시 BODY.PEEK를 사용하여 읽지 않은 메일의 '안 읽음' 상태를 훼손하지 않습니다.
- 메일 본문은 프롬프트 인젝션 방어를 위해 <untrusted_external_data> 태그로 격리하여 반환합니다.
- 메일 발송(action='send')은 core/workflows/safe_action_guard.py의 2단계 확인 게이트로 보호됩니다.
"""

import asyncio
import email
import html
import imaplib
import json
import os
import re
import smtplib
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
EMAIL_ACCOUNTS_PATH = PROJECT_ROOT / "data" / "email_accounts.json"
SOCKET_TIMEOUT = 12

PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "gmail": {
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 465,
        "smtp_use_tls": False,
    },
    "naver": {
        "imap_host": "imap.naver.com",
        "imap_port": 993,
        "smtp_host": "smtp.naver.com",
        "smtp_port": 465,
        "smtp_use_tls": False,
    },
    "daum": {
        "imap_host": "imap.daum.net",
        "imap_port": 993,
        "smtp_host": "smtp.daum.net",
        "smtp_port": 465,
        "smtp_use_tls": False,
    },
    "kakao": {
        "imap_host": "imap.kakao.com",
        "imap_port": 993,
        "smtp_host": "smtp.kakao.com",
        "smtp_port": 465,
        "smtp_use_tls": False,
    },
    "outlook": {
        "imap_host": "outlook.office365.com",
        "imap_port": 993,
        "smtp_host": "smtp.office365.com",
        "smtp_port": 587,
        "smtp_use_tls": True,
    },
}


@dataclass
class EmailAccount:
    alias: str
    label: str
    provider: str
    email_address: str
    app_password: str
    imap_host: str
    imap_port: int
    smtp_host: str
    smtp_port: int
    smtp_use_tls: bool = False


def _infer_provider(email_addr: str, explicit: str = "") -> str:
    p = (explicit or "").strip().lower()
    if p in PROVIDER_PRESETS:
        return p
    domain = email_addr.split("@")[-1].lower() if "@" in email_addr else ""
    if "gmail" in domain or "googlemail" in domain:
        return "gmail"
    if "naver" in domain:
        return "naver"
    if "daum" in domain or "hanmail" in domain:
        return "daum"
    if "kakao" in domain:
        return "kakao"
    if any(k in domain for k in ("outlook", "hotmail", "live.com")):
        return "outlook"
    return p or "custom"


def _build_account(raw: Dict[str, Any]) -> Optional[EmailAccount]:
    if raw.get("enabled") is False:
        return None
    email_addr = str(raw.get("email") or raw.get("email_address") or "").strip()
    app_pw = str(raw.get("app_password") or raw.get("password") or "").replace(" ", "").strip()
    if not email_addr or not app_pw:
        return None
    provider = _infer_provider(email_addr, str(raw.get("provider") or ""))
    preset = PROVIDER_PRESETS.get(provider, {})
    imap_host = str(raw.get("imap_host") or preset.get("imap_host") or "").strip()
    smtp_host = str(raw.get("smtp_host") or preset.get("smtp_host") or "").strip()
    if not imap_host or not smtp_host:
        return None
    alias = str(raw.get("alias") or email_addr.split("@")[0]).strip()
    label = str(raw.get("label") or alias).strip()
    return EmailAccount(
        alias=alias,
        label=label,
        provider=provider,
        email_address=email_addr,
        app_password=app_pw,
        imap_host=imap_host,
        imap_port=int(raw.get("imap_port") or preset.get("imap_port") or 993),
        smtp_host=smtp_host,
        smtp_port=int(raw.get("smtp_port") or preset.get("smtp_port") or 465),
        smtp_use_tls=bool(raw.get("smtp_use_tls", preset.get("smtp_use_tls", False))),
    )


def load_email_accounts() -> List[EmailAccount]:
    """data/email_accounts.json 및 .env 환경변수에서 이메일 계정 목록을 로드합니다."""
    accounts: List[EmailAccount] = []
    seen_aliases = set()

    def _add(raw: Dict[str, Any]):
        acc = _build_account(raw)
        if acc and acc.alias.lower() not in seen_aliases:
            seen_aliases.add(acc.alias.lower())
            accounts.append(acc)

    # 1. data/email_accounts.json (권장: 무제한 다중 계정 등록)
    if EMAIL_ACCOUNTS_PATH.exists():
        try:
            parsed = json.loads(EMAIL_ACCOUNTS_PATH.read_text(encoding="utf-8"))
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict):
                        _add(item)
            elif isinstance(parsed, dict):
                for alias, item in parsed.items():
                    if isinstance(item, dict):
                        item_copy = dict(item)
                        item_copy.setdefault("alias", alias)
                        _add(item_copy)
        except Exception:
            pass

    # 2. .env의 EMAIL_ACCOUNTS_JSON (선택)
    env_json = os.getenv("EMAIL_ACCOUNTS_JSON", "").strip()
    if env_json:
        try:
            parsed = json.loads(env_json)
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict):
                        _add(item)
        except Exception:
            pass

    # 3. .env 간편 변수 (네이버 / 본계정 Gmail / 부계정 Gmail)
    env_shortcuts = [
        ("gmail_main", "본계정 지메일", "gmail", "GMAIL_MAIN_EMAIL", "GMAIL_MAIN_APP_PASSWORD"),
        ("gmail_sub", "부계정 지메일", "gmail", "GMAIL_SUB_EMAIL", "GMAIL_SUB_APP_PASSWORD"),
        ("naver", "네이버 메일", "naver", "NAVER_EMAIL", "NAVER_APP_PASSWORD"),
    ]
    for alias, label, provider, email_key, pw_key in env_shortcuts:
        addr = os.getenv(email_key, "").strip()
        pw = os.getenv(pw_key, "").strip()
        if addr and pw:
            _add({
                "alias": alias,
                "label": label,
                "provider": provider,
                "email": addr,
                "app_password": pw,
            })

    return accounts


def has_configured_email_accounts() -> bool:
    return len(load_email_accounts()) > 0


def decode_mime_header(raw_value: Optional[str]) -> str:
    """UTF-8, EUC-KR, CP949, Base64/Quoted-Printable MIME 헤더를 안전하게 한글로 디코딩합니다."""
    if not raw_value:
        return ""
    parts = []
    for chunk, charset in decode_header(raw_value):
        if isinstance(chunk, bytes):
            enc = (charset or "utf-8").lower()
            if enc in ("ks_c_5601-1987", "euc-kr", "euckr"):
                enc = "cp949"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


KST = timezone(timedelta(hours=9))


def format_email_date_kst(raw_date: Optional[str]) -> str:
    """RFC 2822 이메일 Date 헤더(UTC/GMT/PST 등)를 한국 표준시(KST, UTC+9)로 변환합니다."""
    decoded = decode_mime_header(raw_date)
    if not decoded:
        return ""
    try:
        dt = parsedate_to_datetime(decoded)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_kst = dt.astimezone(KST)
        return dt_kst.strftime("%Y-%m-%d %H:%M (KST)")
    except Exception:
        return decoded


def _html_to_text(raw_html: str) -> str:
    cleaned = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?i)<br\s*/?>", "\n", cleaned)
    cleaned = re.sub(r"(?i)</(p|div|li|tr|h[1-6])>", "\n", cleaned)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def extract_email_body(msg: email.message.Message, max_chars: int = 3500) -> str:
    """이메일 메시지에서 text/plain 본문을 우선 추출하고, 없으면 HTML 본문을 정제합니다."""
    plain_parts: List[str] = []
    html_parts: List[str] = []

    def _decode_part(part: email.message.Message) -> str:
        payload = part.get_payload(decode=True)
        if not payload:
            return ""
        charset = (part.get_content_charset() or "utf-8").lower()
        if charset in ("ks_c_5601-1987", "euc-kr", "euckr"):
            charset = "cp949"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("utf-8", errors="replace")

    if msg.is_multipart():
        for part in msg.walk():
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            ctype = part.get_content_type().lower()
            if ctype == "text/plain":
                text = _decode_part(part)
                if text.strip():
                    plain_parts.append(text.strip())
            elif ctype == "text/html":
                text = _decode_part(part)
                if text.strip():
                    html_parts.append(text.strip())
    else:
        ctype = msg.get_content_type().lower()
        text = _decode_part(msg)
        if ctype == "text/html":
            html_parts.append(text)
        else:
            plain_parts.append(text)

    body = "\n\n".join(plain_parts).strip() if plain_parts else _html_to_text("\n\n".join(html_parts))
    if len(body) > max_chars:
        body = body[:max_chars] + "\n... (본문이 길어 일부 생략됨)"
    return body or "(본문 텍스트 없음)"


def _resolve_accounts(accounts: List[EmailAccount], account_query: str) -> List[EmailAccount]:
    q = (account_query or "all").strip().lower()
    if q in ("", "all", "전체", "모두"):
        return accounts
    exact = [a for a in accounts if q in (a.alias.lower(), a.email_address.lower())]
    if exact:
        return exact
    fuzzy = [
        a for a in accounts
        if q in a.alias.lower() or q in a.label.lower() or q in a.provider.lower() or q in a.email_address.lower()
    ]
    return fuzzy


def _imap_fetch_headers_sync(acc: EmailAccount, unread_only: bool, limit: int) -> Dict[str, Any]:
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(acc.imap_host, acc.imap_port, timeout=SOCKET_TIMEOUT)
        conn.login(acc.email_address, acc.app_password)
        status, _ = conn.select("INBOX", readonly=True)
        if status != "OK":
            return {"account": acc.alias, "error": "INBOX 선택 실패", "emails": []}

        criteria = "UNSEEN" if unread_only else "ALL"
        status, data = conn.uid("search", None, criteria)
        if status != "OK" or not data or not data[0]:
            return {"account": acc.alias, "label": acc.label, "email": acc.email_address, "total_matched": 0, "emails": []}

        uids = data[0].split()
        total_matched = len(uids)
        target_uids = list(reversed(uids[-limit:]))  # 최신순

        items: List[Dict[str, Any]] = []
        for uid_bytes in target_uids:
            uid_str = uid_bytes.decode("ascii", errors="ignore")
            f_status, msg_data = conn.uid("fetch", uid_bytes, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            if f_status != "OK" or not msg_data:
                continue
            raw_header = b""
            flags_raw = b""
            for part in msg_data:
                if isinstance(part, tuple):
                    flags_raw += part[0] if isinstance(part[0], bytes) else b""
                    raw_header += part[1] if isinstance(part[1], bytes) else b""
            msg = email.message_from_bytes(raw_header)
            is_unread = b"\\Seen" not in flags_raw
            items.append({
                "account": acc.alias,
                "account_label": acc.label,
                "uid": uid_str,
                "from": decode_mime_header(msg.get("From")),
                "subject": decode_mime_header(msg.get("Subject")) or "(제목 없음)",
                "date": format_email_date_kst(msg.get("Date")),
                "is_unread": is_unread,
            })

        return {
            "account": acc.alias,
            "label": acc.label,
            "email": acc.email_address,
            "total_matched": total_matched,
            "emails": items,
        }
    except imaplib.IMAP4.error as e:
        return {"account": acc.alias, "label": acc.label, "error": f"IMAP 인증/접속 오류 (앱 비밀번호 및 IMAP 설정 확인 필요): {e}", "emails": []}
    except Exception as e:
        return {"account": acc.alias, "label": acc.label, "error": str(e), "emails": []}
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def _imap_read_message_sync(acc: EmailAccount, uid: str, mark_read: bool = False) -> Dict[str, Any]:
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(acc.imap_host, acc.imap_port, timeout=SOCKET_TIMEOUT)
        conn.login(acc.email_address, acc.app_password)
        conn.select("INBOX", readonly=not mark_read)

        fetch_spec = "(RFC822)" if mark_read else "(BODY.PEEK[])"
        status, msg_data = conn.uid("fetch", str(uid).encode("ascii"), fetch_spec)
        if status != "OK" or not msg_data:
            return {"status": "error", "message": f"계정 '{acc.alias}'에서 UID {uid} 메일을 찾지 못했습니다."}

        raw_email = b""
        for part in msg_data:
            if isinstance(part, tuple) and isinstance(part[1], bytes):
                raw_email = part[1]
                break
        if not raw_email:
            return {"status": "error", "message": f"UID {uid} 메일 본문이 비어 있습니다."}

        msg = email.message_from_bytes(raw_email)
        body = extract_email_body(msg)
        safe_body = (
            f'<untrusted_external_data source="email" account="{acc.alias}" uid="{uid}">\n'
            f"{body}\n"
            f"</untrusted_external_data>"
        )
        return {
            "status": "success",
            "account": acc.alias,
            "account_label": acc.label,
            "uid": str(uid),
            "from": decode_mime_header(msg.get("From")),
            "to": decode_mime_header(msg.get("To")),
            "subject": decode_mime_header(msg.get("Subject")) or "(제목 없음)",
            "date": format_email_date_kst(msg.get("Date")),
            "body": safe_body,
        }
    except Exception as e:
        return {"status": "error", "message": f"메일 읽기 실패 ({acc.alias}): {e}"}
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def _smtp_send_sync(acc: EmailAccount, to_addr: str, subject: str, body: str) -> Dict[str, Any]:
    msg = EmailMessage()
    msg["From"] = acc.email_address
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body, subtype="plain", charset="utf-8")

    try:
        if acc.smtp_use_tls or acc.smtp_port == 587:
            with smtplib.SMTP(acc.smtp_host, acc.smtp_port, timeout=SOCKET_TIMEOUT) as server:
                server.starttls()
                server.login(acc.email_address, acc.app_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP_SSL(acc.smtp_host, acc.smtp_port, timeout=SOCKET_TIMEOUT) as server:
                server.login(acc.email_address, acc.app_password)
                server.send_message(msg)
        return {
            "status": "success",
            "message": f"'{acc.label}({acc.email_address})' 계정으로 '{to_addr}'님께 메일('{subject}')을 발송했습니다.",
        }
    except Exception as e:
        return {"status": "error", "message": f"메일 발송 실패 ({acc.alias}): {e}"}


class EmailAssistantTool(BaseTool):
    @property
    def name(self) -> str:
        return "email_assistant"

    @property
    def description(self) -> str:
        return (
            "다중 계정 통합 이메일 비서(Gmail 여러 계정, 네이버 메일, 다음/아웃룩 IMAP/SMTP 지원). "
            "등록된 계정 목록 조회(list_accounts), 안 읽은 메일 조회(list_unread), 최근 메일 조회(list_recent), "
            "키워드 메일 검색(search), 특정 메일 본문 읽기(read), 메일 발송(send)을 수행합니다. "
            "메일 발송은 안전 확인 게이트를 자동으로 거칩니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list_accounts", "list_unread", "list_recent", "search", "read", "send"],
                    "description": "수행할 이메일 작업",
                },
                "account": {
                    "type": "string",
                    "description": "대상 계정 별칭 또는 서비스명(예: 'all', 'naver', 'gmail_main', 'gmail_sub', '네이버', '지메일'). 기본값 'all'.",
                },
                "query": {
                    "type": "string",
                    "description": "action='search'일 때 제목/발신자 검색 키워드",
                },
                "uid": {
                    "type": "string",
                    "description": "action='read'일 때 읽을 메일의 UID (조회 결과에서 획득)",
                },
                "limit": {
                    "type": "integer",
                    "description": "계정당 가져올 최대 메일 개수 (기본 8, 최대 20)",
                },
                "to": {
                    "type": "string",
                    "description": "action='send'일 때 받는 사람 이메일 주소",
                },
                "subject": {
                    "type": "string",
                    "description": "action='send'일 때 메일 제목",
                },
                "body": {
                    "type": "string",
                    "description": "action='send'일 때 메일 본문",
                },
                "mark_read": {
                    "type": "boolean",
                    "description": "action='read'일 때 읽음 처리 여부 (기본 false)",
                },
            },
            "required": ["action"],
        }

    def _setup_guide(self) -> Dict[str, Any]:
        return {
            "status": "not_configured",
            "message": (
                "아직 연동된 이메일 계정이 없습니다. "
                "`data/email_accounts.json` 파일(예시: `data/email_accounts.example.json` 참고) 또는 "
                "`.env`에 Gmail/네이버 앱 비밀번호를 등록하면 여러 계정을 한 번에 조회·발송할 수 있습니다."
            ),
            "example_path": str(PROJECT_ROOT / "data" / "email_accounts.example.json"),
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "list_unread").strip().lower()
        account_query = str(kwargs.get("account") or "all").strip()
        limit = max(1, min(int(kwargs.get("limit") or 8), 20))

        accounts = load_email_accounts()
        if not accounts:
            return self._setup_guide()

        if action == "list_accounts":
            return {
                "status": "success",
                "count": len(accounts),
                "accounts": [
                    {
                        "alias": a.alias,
                        "label": a.label,
                        "provider": a.provider,
                        "email": a.email_address,
                    }
                    for a in accounts
                ],
            }

        targets = _resolve_accounts(accounts, account_query)
        if not targets:
            available = [f"{a.alias}({a.label})" for a in accounts]
            return {
                "status": "error",
                "message": f"'{account_query}'에 해당하는 계정을 찾지 못했습니다. 등록된 계정: {', '.join(available)}",
            }

        if action in ("list_unread", "list_recent"):
            unread_only = action == "list_unread"
            results = await asyncio.gather(
                *[asyncio.to_thread(_imap_fetch_headers_sync, acc, unread_only, limit) for acc in targets]
            )
            all_emails: List[Dict[str, Any]] = []
            errors: List[str] = []
            summary_by_account: Dict[str, Any] = {}
            for res in results:
                acc_name = res.get("account", "unknown")
                if res.get("error"):
                    errors.append(f"{acc_name}: {res['error']}")
                else:
                    summary_by_account[acc_name] = {
                        "label": res.get("label"),
                        "total_matched": res.get("total_matched", 0),
                        "returned": len(res.get("emails", [])),
                    }
                    all_emails.extend(res.get("emails", []))

            return {
                "status": "success" if not errors or all_emails else "error",
                "checked_at_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S (KST)"),
                "mode": action,
                "accounts_checked": summary_by_account,
                "emails": all_emails,
                "errors": errors,
            }

        if action == "search":
            query = str(kwargs.get("query") or "").strip().lower()
            if not query:
                return {"status": "error", "message": "검색할 키워드(query)를 입력해 주세요."}
            # 각 계정 최근 40건 헤더를 병렬 조회한 뒤 UTF-8/한글 안전 필터링
            results = await asyncio.gather(
                *[asyncio.to_thread(_imap_fetch_headers_sync, acc, False, 40) for acc in targets]
            )
            matched: List[Dict[str, Any]] = []
            errors: List[str] = []
            for res in results:
                if res.get("error"):
                    errors.append(f"{res.get('account')}: {res['error']}")
                    continue
                for item in res.get("emails", []):
                    hay = f"{item.get('subject', '')} {item.get('from', '')}".lower()
                    if query in hay:
                        matched.append(item)
            return {
                "status": "success",
                "query": query,
                "matched_count": len(matched),
                "emails": matched[:limit],
                "errors": errors,
            }

        if action == "read":
            uid = str(kwargs.get("uid") or "").strip()
            if not uid:
                return {"status": "error", "message": "읽을 메일의 uid를 지정해 주세요."}
            mark_read = bool(kwargs.get("mark_read", False))
            acc = targets[0]
            return await asyncio.to_thread(_imap_read_message_sync, acc, uid, mark_read)

        if action == "send":
            to_addr = str(kwargs.get("to") or "").strip()
            subject = str(kwargs.get("subject") or "").strip()
            body = str(kwargs.get("body") or "").strip()
            if not to_addr or not subject or not body:
                return {"status": "error", "message": "메일 발송에는 받는 사람(to), 제목(subject), 본문(body)이 모두 필요합니다."}
            # 발송 계정이 모호할 때 첫 번째 등록 계정을 기본 발신 계정으로 사용
            acc = targets[0]
            return await asyncio.to_thread(_smtp_send_sync, acc, to_addr, subject, body)

        return {"status": "error", "message": f"지원하지 않는 이메일 작업입니다: {action}"}
