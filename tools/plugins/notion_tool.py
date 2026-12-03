"""
tools/plugins/notion_tool.py
[Track 1] 피루 ↔ 노션(Notion) 양방향 연동 도구
- 별도 SDK 없이 표준 Notion REST API (httpx 비동기 호출)로 동작합니다.
- 기능: 연결된 페이지 목록 조회(list_pages), 검색(search), 페이지 본문 읽기(read_page),
        새 페이지/DB 항목 생성(create_page), 기존 페이지에 내용 덧붙이기(append_block).
- 보안: 노션 페이지 본문은 <untrusted_external_data>로 격리하여 반환합니다.
"""

import os
import re
from typing import Any, Dict, List, Optional

import httpx

from tools.base import BaseTool


NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
HTTP_TIMEOUT = 15.0


def normalize_notion_id(raw_id_or_url: str) -> str:
    """노션 페이지 URL 또는 하이픈 없는 32자리 ID를 표준 UUID(8-4-4-4-12)로 정규화합니다."""
    text = (raw_id_or_url or "").strip()
    if not text:
        return ""
    # 이미 하이픈 포함 UUID인 경우
    m_uuid = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})", text)
    if m_uuid:
        return m_uuid.group(1).lower()
    # URL 끝이나 문자열에 붙은 32자리 hex 추출
    m_hex = re.search(r"([0-9a-fA-F]{32})(?:[?#].*)?$", text)
    if not m_hex:
        m_hex = re.search(r"([0-9a-fA-F]{32})", text)
    if m_hex:
        h = m_hex.group(1).lower()
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
    return text


def _rich_text_to_plain(rich_texts: List[Dict[str, Any]]) -> str:
    return "".join(
        str(rt.get("plain_text") or (rt.get("text") or {}).get("content") or "")
        for rt in (rich_texts or [])
    )


def extract_page_title(item: Dict[str, Any]) -> str:
    """Notion page 또는 database 객체에서 제목 문자열을 추출합니다."""
    obj_type = item.get("object")
    if obj_type == "database":
        title = _rich_text_to_plain(item.get("title", []))
        return title.strip() or "(제목 없는 데이터베이스)"
    props = item.get("properties") or {}
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            title = _rich_text_to_plain(prop.get("title", []))
            if title.strip():
                return title.strip()
    return "(제목 없는 페이지)"


def blocks_to_markdown(blocks: List[Dict[str, Any]], max_chars: int = 3500) -> str:
    """Notion 블록 리스트를 읽기 쉬운 마크다운 텍스트로 변환합니다."""
    lines: List[str] = []
    for blk in blocks:
        btype = blk.get("type", "")
        data = blk.get(btype) or {}
        text = _rich_text_to_plain(data.get("rich_text", []))
        if btype == "heading_1":
            lines.append(f"# {text}")
        elif btype == "heading_2":
            lines.append(f"## {text}")
        elif btype == "heading_3":
            lines.append(f"### {text}")
        elif btype == "bulleted_list_item":
            lines.append(f"- {text}")
        elif btype == "numbered_list_item":
            lines.append(f"1. {text}")
        elif btype == "to_do":
            mark = "x" if data.get("checked") else " "
            lines.append(f"- [{mark}] {text}")
        elif btype == "quote":
            lines.append(f"> {text}")
        elif btype == "callout":
            lines.append(f"[참고] {text}")
        elif btype == "code":
            lang = data.get("language") or ""
            lines.append(f"```{lang}\n{text}\n```")
        elif btype == "divider":
            lines.append("---")
        elif text.strip():
            lines.append(text)

    joined = "\n".join(lines).strip()
    if len(joined) > max_chars:
        joined = joined[:max_chars] + "\n... (페이지 내용이 길어 일부 생략됨)"
    return joined or "(본문 블록 없음)"


def markdown_to_notion_blocks(content: str) -> List[Dict[str, Any]]:
    """간단한 마크다운 텍스트를 Notion API 블록 배열로 변환합니다 (블록당 1900자 분할)."""
    blocks: List[Dict[str, Any]] = []
    if not content:
        return blocks

    def _rt(text: str) -> List[Dict[str, Any]]:
        return [{"type": "text", "text": {"content": text}}]

    def _chunk_text(text: str, size: int = 1900) -> List[str]:
        return [text[i:i + size] for i in range(0, len(text), size)] or [""]

    for raw_line in content.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue

        stripped = line.lstrip()
        if stripped.startswith("### "):
            btype, body = "heading_3", stripped[4:].strip()
        elif stripped.startswith("## "):
            btype, body = "heading_2", stripped[3:].strip()
        elif stripped.startswith("# "):
            btype, body = "heading_1", stripped[2:].strip()
        elif stripped.startswith("- [x] ") or stripped.startswith("- [X] "):
            btype, body = "to_do_checked", stripped[6:].strip()
        elif stripped.startswith("- [ ] "):
            btype, body = "to_do_unchecked", stripped[6:].strip()
        elif stripped.startswith("- ") or stripped.startswith("* "):
            btype, body = "bulleted_list_item", stripped[2:].strip()
        elif stripped.startswith("> "):
            btype, body = "quote", stripped[2:].strip()
        else:
            btype, body = "paragraph", stripped

        for chunk in _chunk_text(body):
            if btype == "to_do_checked":
                blocks.append({"object": "block", "type": "to_do", "to_do": {"rich_text": _rt(chunk), "checked": True}})
            elif btype == "to_do_unchecked":
                blocks.append({"object": "block", "type": "to_do", "to_do": {"rich_text": _rt(chunk), "checked": False}})
            else:
                blocks.append({"object": "block", "type": btype, btype: {"rich_text": _rt(chunk)}})

        if len(blocks) >= 95:  # Notion API 요청당 최대 100블록 제한 준수
            break

    return blocks


def is_valid_notion_uuid(val: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", (val or "").strip()))


async def _resolve_page_by_title(client: httpx.AsyncClient, headers: Dict[str, str], title_query: str) -> Optional[Dict[str, Any]]:
    """페이지 제목 키워드로 노션 페이지를 검색해 가장 잘 일치하는 page/database 객체를 반환합니다."""
    q = (title_query or "").strip()
    if not q:
        return None
    resp = await client.post(
        f"{NOTION_API_BASE}/search",
        headers=headers,
        json={"query": q, "page_size": 10, "sort": {"direction": "descending", "timestamp": "last_edited_time"}},
    )
    if resp.status_code != 200:
        return None
    results = resp.json().get("results", [])
    if not results:
        return None
    q_low = q.lower()
    # 1순위: 정확히 일치, 2순위: 제목에 포함, 3순위: 검색 첫 결과
    for item in results:
        if extract_page_title(item).lower() == q_low:
            return item
    for item in results:
        if q_low in extract_page_title(item).lower():
            return item
    return results[0]


class NotionAssistantTool(BaseTool):
    @property
    def name(self) -> str:
        return "notion_assistant"

    @property
    def description(self) -> str:
        return (
            "피루 ↔ 노션(Notion) 양방향 연동 도구. "
            "연결된 노션 페이지/DB 목록 조회(list_pages), 키워드 검색(search), "
            "페이지 본문 읽기(read_page), 새 페이지/DB 항목 생성(create_page), "
            "기존 페이지에 내용 덧붙이기(append_block)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list_pages", "search", "read_page", "create_page", "append_block"],
                    "description": "수행할 노션 작업",
                },
                "query": {
                    "type": "string",
                    "description": "action='search'일 때 검색할 페이지/DB 제목 키워드",
                },
                "page_id": {
                    "type": "string",
                    "description": "action='read_page' 또는 'append_block'일 때 대상 노션 페이지 ID, URL 또는 페이지 제목(예: 'Piru(피루)')",
                },
                "page_title": {
                    "type": "string",
                    "description": "page_id를 모를 때 대상 노션 페이지 제목(예: 'Piru', 'Piru(피루)')을 넣으면 자동으로 검색해 처리합니다.",
                },
                "parent_id": {
                    "type": "string",
                    "description": "action='create_page'일 때 상위 페이지 또는 데이터베이스 ID, URL 또는 제목 (미지정 시 기본 상위 페이지 사용)",
                },
                "title": {
                    "type": "string",
                    "description": "action='create_page'일 때 새 페이지 제목",
                },
                "content": {
                    "type": "string",
                    "description": "action='create_page' 또는 'append_block'일 때 기록할 본문 내용(마크다운 지원)",
                },
                "limit": {
                    "type": "integer",
                    "description": "조회/검색 시 최대 반환 개수 (기본 10, 최대 20)",
                },
            },
            "required": ["action"],
        }

    def _get_headers(self) -> Optional[Dict[str, str]]:
        api_key = os.getenv("NOTION_API_KEY", "").strip()
        if not api_key:
            return None
        return {
            "Authorization": f"Bearer {api_key}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        }

    def _setup_guide(self) -> Dict[str, Any]:
        return {
            "status": "not_configured",
            "message": (
                "아직 노션(Notion) API 키가 설정되지 않았습니다. "
                "1) https://www.notion.so/my-integrations 에서 새 통합을 만들어 토큰(ntn_...)을 복사하고, "
                "2) `.env`에 `NOTION_API_KEY=토큰값`을 입력한 뒤, "
                "3) 노션에서 피루가 접근할 페이지 우측 상단 `⋯ → 연결(Connections)`에서 해당 통합을 추가해 주세요."
            ),
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        headers = self._get_headers()
        if not headers:
            return self._setup_guide()

        action = str(kwargs.get("action") or "list_pages").strip().lower()
        limit = max(1, min(int(kwargs.get("limit") or 10), 20))

        try:
            async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
                if action in ("list_pages", "search"):
                    payload: Dict[str, Any] = {
                        "page_size": limit,
                        "sort": {"direction": "descending", "timestamp": "last_edited_time"},
                    }
                    if action == "search":
                        query = str(kwargs.get("query") or "").strip()
                        if query:
                            payload["query"] = query

                    resp = await client.post(f"{NOTION_API_BASE}/search", headers=headers, json=payload)
                    if resp.status_code != 200:
                        return {"status": "error", "message": f"노션 API 오류 ({resp.status_code}): {resp.text[:300]}"}

                    results = resp.json().get("results", [])
                    items = [
                        {
                            "id": item.get("id"),
                            "object": item.get("object"),
                            "title": extract_page_title(item),
                            "url": item.get("url"),
                            "last_edited_time": item.get("last_edited_time"),
                        }
                        for item in results
                    ]
                    return {
                        "status": "success",
                        "count": len(items),
                        "items": items,
                        "hint": "연결된 페이지가 0개라면 노션 페이지 우측 상단 '⋯ → 연결'에서 통합을 추가해 주세요." if not items else "",
                    }

                if action == "read_page":
                    raw_target = str(kwargs.get("page_id") or kwargs.get("page_title") or kwargs.get("query") or "").strip()
                    page_id = normalize_notion_id(raw_target)
                    if not is_valid_notion_uuid(page_id) and raw_target:
                        found = await _resolve_page_by_title(client, headers, raw_target)
                        if found:
                            page_id = found.get("id", "")
                    if not is_valid_notion_uuid(page_id):
                        return {"status": "error", "message": f"노션에서 '{raw_target}' 페이지를 찾지 못했습니다. 연결된 페이지 목록을 먼저 확인해 주세요."}

                    page_resp = await client.get(f"{NOTION_API_BASE}/pages/{page_id}", headers=headers)
                    if page_resp.status_code != 200:
                        return {"status": "error", "message": f"노션 페이지 조회 실패 ({page_resp.status_code}): {page_resp.text[:300]}"}
                    page_obj = page_resp.json()
                    title = extract_page_title(page_obj)

                    blk_resp = await client.get(
                        f"{NOTION_API_BASE}/blocks/{page_id}/children?page_size=100",
                        headers=headers,
                    )
                    blocks = blk_resp.json().get("results", []) if blk_resp.status_code == 200 else []
                    md_body = blocks_to_markdown(blocks)
                    safe_body = (
                        f'<untrusted_external_data source="notion" page_id="{page_id}">\n'
                        f"{md_body}\n"
                        f"</untrusted_external_data>"
                    )
                    return {
                        "status": "success",
                        "page_id": page_id,
                        "title": title,
                        "url": page_obj.get("url"),
                        "last_edited_time": page_obj.get("last_edited_time"),
                        "content": safe_body,
                    }

                if action == "create_page":
                    title = str(kwargs.get("title") or "").strip() or "피루 메모"
                    content = str(kwargs.get("content") or "").strip()
                    parent_raw = str(kwargs.get("parent_id") or os.getenv("NOTION_DEFAULT_PARENT_ID", "")).strip()
                    parent_id = normalize_notion_id(parent_raw)

                    # 상위 ID가 미지정이면 연결된 페이지 중 첫 번째를 자동 탐색
                    parent_type = "page_id"
                    title_prop_name = "title"
                    if not parent_id:
                        s_resp = await client.post(
                            f"{NOTION_API_BASE}/search",
                            headers=headers,
                            json={"page_size": 5, "sort": {"direction": "descending", "timestamp": "last_edited_time"}},
                        )
                        candidates = s_resp.json().get("results", []) if s_resp.status_code == 200 else []
                        if not candidates:
                            return {
                                "status": "error",
                                "message": "상위 페이지(parent_id)가 지정되지 않았고 연결된 노션 페이지도 없습니다. 노션 페이지 우측 상단 '⋯ → 연결'에서 피루 통합을 먼저 추가해 주세요.",
                            }
                        first = candidates[0]
                        parent_id = first.get("id", "")
                        if first.get("object") == "database":
                            parent_type = "database_id"
                            for pname, pval in (first.get("properties") or {}).items():
                                if isinstance(pval, dict) and pval.get("type") == "title":
                                    title_prop_name = pname
                                    break
                    else:
                        # 지정된 parent_id가 database인지 page인지 자동 판별
                        db_check = await client.get(f"{NOTION_API_BASE}/databases/{parent_id}", headers=headers)
                        if db_check.status_code == 200:
                            parent_type = "database_id"
                            db_props = db_check.json().get("properties") or {}
                            for pname, pval in db_props.items():
                                if isinstance(pval, dict) and pval.get("type") == "title":
                                    title_prop_name = pname
                                    break

                    create_payload: Dict[str, Any] = {
                        "parent": {parent_type: parent_id},
                        "properties": {
                            title_prop_name: {
                                "title": [{"type": "text", "text": {"content": title}}]
                            }
                        },
                    }
                    children = markdown_to_notion_blocks(content)
                    if children:
                        create_payload["children"] = children

                    c_resp = await client.post(f"{NOTION_API_BASE}/pages", headers=headers, json=create_payload)
                    if c_resp.status_code not in (200, 201):
                        return {"status": "error", "message": f"노션 페이지 생성 실패 ({c_resp.status_code}): {c_resp.text[:300]}"}
                    created = c_resp.json()
                    return {
                        "status": "success",
                        "page_id": created.get("id"),
                        "title": title,
                        "url": created.get("url"),
                        "message": f"노션에 '{title}' 페이지를 생성했습니다.",
                    }

                if action == "append_block":
                    raw_target = str(
                        kwargs.get("page_id")
                        or kwargs.get("page_title")
                        or kwargs.get("title")
                        or os.getenv("NOTION_DEFAULT_PARENT_ID", "")
                    ).strip()
                    content = str(kwargs.get("content") or "").strip()
                    if not raw_target or not content:
                        return {"status": "error", "message": "내용을 추가할 대상 페이지(page_id 또는 page_title)와 content가 모두 필요합니다."}
                    page_id = normalize_notion_id(raw_target)
                    resolved_title = raw_target
                    if not is_valid_notion_uuid(page_id):
                        found = await _resolve_page_by_title(client, headers, raw_target)
                        if not found:
                            return {"status": "error", "message": f"노션에서 '{raw_target}' 페이지를 찾지 못했습니다."}
                        page_id = found.get("id", "")
                        resolved_title = extract_page_title(found)
                    children = markdown_to_notion_blocks(content)
                    a_resp = await client.patch(
                        f"{NOTION_API_BASE}/blocks/{page_id}/children",
                        headers=headers,
                        json={"children": children},
                    )
                    if a_resp.status_code != 200:
                        return {"status": "error", "message": f"노션 블록 추가 실패 ({a_resp.status_code}): {a_resp.text[:300]}"}
                    return {
                        "status": "success",
                        "page_id": page_id,
                        "title": resolved_title,
                        "added_blocks": len(children),
                        "message": f"노션 '{resolved_title}' 페이지 맨 하단에 {len(children)}개 블록을 실제로 추가했습니다.",
                    }

                return {"status": "error", "message": f"지원하지 않는 노션 작업입니다: {action}"}
        except Exception as e:
            return {"status": "error", "message": f"노션 연동 오류: {e}"}
