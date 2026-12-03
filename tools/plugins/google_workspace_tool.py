"""
tools/plugins/google_workspace_tool.py
[Track 1] Google Drive · Docs · Sheets 통합 연동 도구
- 기존 data/token.json (OAuth 2.0)을 공유하여 Google Drive 파일 검색,
  Google Docs 문서 읽기/초안 생성, Google Sheets 조회/행 추가/새 시트 생성을 지원합니다.
- 파일 ID·URL뿐만 아니라 한글 파일 제목(예: '가계부', '학업계획서')으로도 자동 검색해 1회 호출로 처리합니다.
- 외부 문서/시트 본문은 프롬프트 인젝션 방어를 위해 <untrusted_external_data>로 격리하여 반환합니다.
"""

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
TOKEN_FILE = DATA_DIR / "token.json"

REQUIRED_SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets",
]

DRIVE_MIME_DOC = "application/vnd.google-apps.document"
DRIVE_MIME_SHEET = "application/vnd.google-apps.spreadsheet"


def extract_google_file_id(raw: str) -> str:
    """Google Drive/Docs/Sheets URL에서 파일 ID를 추출하거나, 이미 ID 형태면 그대로 반환합니다."""
    text = (raw or "").strip()
    if not text:
        return ""
    m_d = re.search(r"/d/([a-zA-Z0-9_-]{15,})", text)
    if m_d:
        return m_d.group(1)
    m_q = re.search(r"[?&]id=([a-zA-Z0-9_-]{15,})", text)
    if m_q:
        return m_q.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", text):
        return text
    return ""


def _load_credentials() -> Tuple[Optional[Any], Optional[str]]:
    """data/token.json에서 OAuth 자격증명을 로드하고 만료 시 자동 갱신합니다."""
    if not TOKEN_FILE.exists():
        return None, (
            "구글 인증 토큰(`data/token.json`)이 없습니다. "
            "터미널에서 `python authenticate_google.py`를 실행해 구글 계정 인증을 먼저 완료해 주세요."
        )
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
    except ImportError:
        return None, "구글 API 라이브러리(`google-api-python-client`, `google-auth-oauthlib`)가 설치되어 있지 않습니다."

    try:
        token_data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        granted_scopes = set(token_data.get("scopes") or [])
        needed_ws = {
            "https://www.googleapis.com/auth/drive",
            "https://www.googleapis.com/auth/documents",
            "https://www.googleapis.com/auth/spreadsheets",
        }
        if granted_scopes and not needed_ws.issubset(granted_scopes):
            return None, (
                "현재 `data/token.json`에는 캘린더 권한만 들어 있어 Drive/Docs/Sheets에 접근할 수 없습니다. "
                "Google Cloud Console에서 Google Drive API · Google Docs API · Google Sheets API를 사용 설정한 뒤, "
                "터미널에서 `python authenticate_google.py`를 1회 다시 실행해 권한을 갱신해 주세요."
            )

        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), REQUIRED_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        if not creds or not creds.valid:
            return None, "구글 인증 토큰이 만료되었습니다. `python authenticate_google.py`를 다시 실행해 주세요."
        return creds, None
    except Exception as e:
        return None, f"구글 인증 토큰 로드 실패: {e}"


def _extract_doc_text(doc_json: Dict[str, Any], max_chars: int = 3500) -> str:
    """Google Docs API 응답 JSON에서 본문 텍스트를 깔끔하게 추출합니다."""
    parts: List[str] = []
    body = doc_json.get("body") or {}
    for elem in body.get("content", []):
        para = elem.get("paragraph")
        if para:
            line = "".join(
                str((el.get("textRun") or {}).get("content") or "")
                for el in para.get("elements", [])
            )
            if line:
                parts.append(line)
        table = elem.get("table")
        if table:
            for row in table.get("tableRows", []):
                cells = []
                for cell in row.get("tableCells", []):
                    cell_txt = []
                    for c_el in cell.get("content", []):
                        c_para = c_el.get("paragraph")
                        if c_para:
                            cell_txt.append(
                                "".join(
                                    str((e.get("textRun") or {}).get("content") or "")
                                    for e in c_para.get("elements", [])
                                ).strip()
                            )
                    cells.append(" ".join(t for t in cell_txt if t))
                parts.append(" | ".join(cells) + "\n")

    joined = "".join(parts).strip()
    if len(joined) > max_chars:
        joined = joined[:max_chars] + "\n... (문서가 길어 일부 생략됨)"
    return joined or "(문서 본문 없음)"


def _resolve_file_id_sync(drive_svc: Any, raw_target: str, expected_mime: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """ID/URL 또는 파일 제목으로 Drive 파일 ID와 이름을 해석합니다."""
    fid = extract_google_file_id(raw_target)
    if fid:
        return fid, raw_target

    name_q = (raw_target or "").strip().replace("'", "\\'")
    if not name_q:
        return None, None
    q_parts = [f"name contains '{name_q}'", "trashed = false"]
    if expected_mime:
        q_parts.append(f"mimeType = '{expected_mime}'")
    res = (
        drive_svc.files()
        .list(
            q=" and ".join(q_parts),
            pageSize=5,
            orderBy="modifiedTime desc",
            fields="files(id, name, mimeType)",
        )
        .execute()
    )
    files = res.get("files", [])
    if not files:
        return None, None
    return files[0]["id"], files[0]["name"]


def _execute_workspace_sync(action: str, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    creds, err = _load_credentials()
    if err or not creds:
        return {"status": "auth_required", "message": err or "구글 인증이 필요합니다."}

    from googleapiclient.discovery import build

    limit = max(1, min(int(kwargs.get("limit") or 10), 25))

    if action == "search_drive":
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        query = str(kwargs.get("query") or "").strip().replace("'", "\\'")
        q_str = "trashed = false"
        if query:
            q_str = f"(name contains '{query}' or fullText contains '{query}') and trashed = false"
        res = (
            drive.files()
            .list(
                q=q_str,
                pageSize=limit,
                orderBy="modifiedTime desc",
                fields="files(id, name, mimeType, modifiedTime, webViewLink)",
            )
            .execute()
        )
        files = res.get("files", [])
        return {
            "status": "success",
            "count": len(files),
            "files": files,
        }

    if action == "read_doc":
        raw_target = str(kwargs.get("file_id") or kwargs.get("file_name") or kwargs.get("query") or "").strip()
        if not raw_target:
            return {"status": "error", "message": "읽을 구글 문서의 제목(file_name) 또는 ID/URL(file_id)을 지정해 주세요."}
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        fid, resolved_name = _resolve_file_id_sync(drive, raw_target, expected_mime=DRIVE_MIME_DOC)
        if not fid:
            return {"status": "error", "message": f"구글 드라이브에서 '{raw_target}' 문서를 찾지 못했습니다."}
        docs = build("docs", "v1", credentials=creds, cache_discovery=False)
        doc_obj = docs.documents().get(documentId=fid).execute()
        title = doc_obj.get("title") or resolved_name or "(제목 없음)"
        body_text = _extract_doc_text(doc_obj)
        safe_body = (
            f'<untrusted_external_data source="google_doc" file_id="{fid}">\n'
            f"{body_text}\n"
            f"</untrusted_external_data>"
        )
        return {
            "status": "success",
            "file_id": fid,
            "title": title,
            "url": f"https://docs.google.com/document/d/{fid}/edit",
            "content": safe_body,
        }

    if action == "create_doc":
        title = str(kwargs.get("title") or "").strip() or "피루 문서 초안"
        content = str(kwargs.get("content") or "").strip()
        docs = build("docs", "v1", credentials=creds, cache_discovery=False)
        created = docs.documents().create(body={"title": title}).execute()
        doc_id = created.get("documentId")
        if content and doc_id:
            docs.documents().batchUpdate(
                documentId=doc_id,
                body={
                    "requests": [
                        {"insertText": {"location": {"index": 1}, "text": content}}
                    ]
                },
            ).execute()
        return {
            "status": "success",
            "document_id": doc_id,
            "title": title,
            "url": f"https://docs.google.com/document/d/{doc_id}/edit",
            "message": f"구글 문서 '{title}'을 생성했습니다.",
        }

    if action == "read_sheet":
        raw_target = str(kwargs.get("spreadsheet_id") or kwargs.get("file_id") or kwargs.get("file_name") or kwargs.get("query") or "").strip()
        if not raw_target:
            return {"status": "error", "message": "읽을 구글 시트의 제목(file_name) 또는 ID/URL(spreadsheet_id)을 지정해 주세요."}
        sheet_range = str(kwargs.get("sheet_range") or "A1:J30").strip()
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        sid, resolved_name = _resolve_file_id_sync(drive, raw_target, expected_mime=DRIVE_MIME_SHEET)
        if not sid:
            return {"status": "error", "message": f"구글 드라이브에서 '{raw_target}' 스프레드시트를 찾지 못했습니다."}
        sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
        res = sheets.spreadsheets().values().get(spreadsheetId=sid, range=sheet_range).execute()
        rows = res.get("values", [])
        table_text = "\n".join(" | ".join(str(c) for c in row) for row in rows)
        safe_table = (
            f'<untrusted_external_data source="google_sheet" spreadsheet_id="{sid}">\n'
            f"{table_text[:3500] or '(비어 있는 시트)'}\n"
            f"</untrusted_external_data>"
        )
        return {
            "status": "success",
            "spreadsheet_id": sid,
            "title": resolved_name,
            "range": sheet_range,
            "row_count": len(rows),
            "url": f"https://docs.google.com/spreadsheets/d/{sid}/edit",
            "content": safe_table,
        }

    if action == "append_sheet_row":
        raw_target = str(kwargs.get("spreadsheet_id") or kwargs.get("file_id") or kwargs.get("file_name") or "").strip()
        values = kwargs.get("values")
        if not raw_target or not isinstance(values, list) or not values:
            return {"status": "error", "message": "대상 시트(file_name 또는 spreadsheet_id)와 추가할 행 배열(values)이 필요합니다."}
        sheet_range = str(kwargs.get("sheet_range") or "A1").strip()
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        sid, resolved_name = _resolve_file_id_sync(drive, raw_target, expected_mime=DRIVE_MIME_SHEET)
        if not sid:
            return {"status": "error", "message": f"구글 드라이브에서 '{raw_target}' 스프레드시트를 찾지 못했습니다."}
        sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
        row_values = [str(v) for v in values]
        res = (
            sheets.spreadsheets()
            .values()
            .append(
                spreadsheetId=sid,
                range=sheet_range,
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": [row_values]},
            )
            .execute()
        )
        updated_range = (res.get("updates") or {}).get("updatedRange", sheet_range)
        return {
            "status": "success",
            "spreadsheet_id": sid,
            "title": resolved_name,
            "updated_range": updated_range,
            "url": f"https://docs.google.com/spreadsheets/d/{sid}/edit",
            "message": f"구글 시트 '{resolved_name}'({updated_range})에 행 {row_values}을 추가했습니다.",
        }

    if action == "create_sheet":
        title = str(kwargs.get("title") or "").strip() or "피루 스프레드시트"
        headers = kwargs.get("values") or kwargs.get("headers")
        sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
        created = sheets.spreadsheets().create(body={"properties": {"title": title}}).execute()
        sid = created.get("spreadsheetId")
        if sid and isinstance(headers, list) and headers:
            sheets.spreadsheets().values().update(
                spreadsheetId=sid,
                range="A1",
                valueInputOption="USER_ENTERED",
                body={"values": [[str(h) for h in headers]]},
            ).execute()
        return {
            "status": "success",
            "spreadsheet_id": sid,
            "title": title,
            "url": f"https://docs.google.com/spreadsheets/d/{sid}/edit",
            "message": f"구글 스프레드시트 '{title}'을 생성했습니다.",
        }

    return {"status": "error", "message": f"지원하지 않는 Google Workspace 작업입니다: {action}"}


class GoogleWorkspaceTool(BaseTool):
    @property
    def name(self) -> str:
        return "google_workspace"

    @property
    def description(self) -> str:
        return (
            "Google Drive · Docs · Sheets 통합 연동 도구. "
            "드라이브 파일 검색(search_drive), 구글 문서 본문 읽기(read_doc), 새 구글 문서 초안 생성(create_doc), "
            "구글 시트 데이터 읽기(read_sheet), 구글 시트에 새 행 추가(append_sheet_row — 가계부·학습 로그 기록), "
            "새 구글 시트 생성(create_sheet)을 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "search_drive",
                        "read_doc",
                        "create_doc",
                        "read_sheet",
                        "append_sheet_row",
                        "create_sheet",
                    ],
                    "description": "수행할 Google Workspace 작업",
                },
                "query": {
                    "type": "string",
                    "description": "search_drive 시 파일명/내용 검색 키워드",
                },
                "file_name": {
                    "type": "string",
                    "description": "읽거나 행을 추가할 구글 문서/시트 제목 (예: '가계부', '공부 기록', '학업계획서')",
                },
                "file_id": {
                    "type": "string",
                    "description": "구글 문서/드라이브 파일 ID 또는 URL",
                },
                "spreadsheet_id": {
                    "type": "string",
                    "description": "구글 스프레드시트 ID 또는 URL",
                },
                "sheet_range": {
                    "type": "string",
                    "description": "시트 범위 (예: 'A1:F20' 또는 '시트1!A1'). 기본값 읽기 'A1:J30', 추가 'A1'",
                },
                "title": {
                    "type": "string",
                    "description": "create_doc / create_sheet 시 새 파일 제목",
                },
                "content": {
                    "type": "string",
                    "description": "create_doc 시 문서 본문 내용",
                },
                "values": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "append_sheet_row 시 추가할 한 행의 셀 값 목록(예: ['2026-12-02', '점심', '12000']), 또는 create_sheet 시 첫 행 헤더 목록",
                },
                "limit": {
                    "type": "integer",
                    "description": "search_drive 최대 반환 개수 (기본 10)",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "search_drive").strip().lower()
        try:
            return await asyncio.to_thread(_execute_workspace_sync, action, kwargs)
        except Exception as e:
            return {"status": "error", "message": f"Google Workspace 실행 오류: {e}"}
