"""
tools/plugins/web_archiver_tool.py
[Track 1] 유튜브 영상 & 웹 아티클 원클릭 아카이빙 도구
- 유튜브 URL(자막/설명 추출) 또는 기술 블로그·뉴스·웹 아티클 URL(본문 추출)을 파싱해
  핵심 내용·태그·출처 URL과 함께 data/knowledge/에 마크다운(.md)으로 저장하고
  SQLite 하이브리드 시맨틱 RAG 벡터 DB에 즉시 색인합니다.
- 외부 본문/자막은 프롬프트 인젝션 방어를 위해 <untrusted_external_data>로 격리하여 반환합니다.
"""

import asyncio
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

from core.vector_store import KNOWLEDGE_DIR, vector_store
from tools.base import BaseTool


HTTP_TIMEOUT = 15.0
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def extract_youtube_video_id(url: str) -> Optional[str]:
    """유튜브 URL(watch, youtu.be, shorts, embed)에서 11자리 video_id를 추출합니다."""
    u = (url or "").strip()
    if not u:
        return None
    parsed = urlparse(u)
    host = (parsed.netloc or "").lower()
    path = parsed.path or ""

    if "youtu.be" in host:
        vid = path.lstrip("/").split("/")[0]
        return vid if len(vid) == 11 else None
    if "youtube.com" in host or "youtube-nocookie.com" in host:
        if path.startswith("/watch"):
            qs = parse_qs(parsed.query)
            vid = (qs.get("v") or [""])[0]
            return vid if len(vid) == 11 else None
        for prefix in ("/shorts/", "/embed/", "/live/"):
            if path.startswith(prefix):
                vid = path[len(prefix):].split("/")[0]
                return vid if len(vid) == 11 else None
    return None


def _parse_caption_xml(xml_text: str) -> str:
    """유튜브 timedtext XML에서 자막 텍스트만 깔끔하게 추출합니다."""
    try:
        root = ET.fromstring(xml_text)
        lines: List[str] = []
        for elem in root.iter():
            if elem.tag.endswith("text") or elem.tag.endswith("s"):
                txt = html.unescape("".join(elem.itertext())).strip()
                txt = re.sub(r"\s+", " ", txt)
                if txt:
                    lines.append(txt)
        return "\n".join(lines).strip()
    except Exception:
        cleaned = re.sub(r"<[^>]+>", " ", xml_text or "")
        return re.sub(r"\s+", " ", html.unescape(cleaned)).strip()


def _extract_article_from_html(raw_html: str) -> Tuple[str, str]:
    """HTML 페이지에서 제목과 핵심 본문 텍스트만 정제해 추출합니다."""
    soup = BeautifulSoup(raw_html or "", "html.parser")

    title = ""
    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        title = str(og_title["content"]).strip()
    if not title and soup.title and soup.title.string:
        title = soup.title.string.strip()

    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "iframe", "svg"]):
        tag.decompose()

    container = soup.find("article") or soup.find("main") or soup.body or soup
    raw_text = container.get_text(separator="\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_text.splitlines()]
    filtered = [ln for ln in lines if len(ln) >= 2]
    body = "\n".join(filtered)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return title or "웹 아티클", body


async def _fetch_youtube_content(video_id: str, url: str) -> Dict[str, Any]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    title = f"YouTube_{video_id}"
    transcript = ""
    description = ""

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True, headers=headers) as client:
        page_resp = await client.get(f"https://www.youtube.com/watch?v={video_id}")
        page_html = page_resp.text if page_resp.status_code == 200 else ""

        # 제목 추출
        m_title = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)+)"', page_html)
        if m_title:
            try:
                title = json.loads(f'"{m_title.group(1)}"')
            except Exception:
                title = m_title.group(1)

        # 설명 추출 (자막이 없을 때 폴백용)
        m_desc = re.search(r'"shortDescription"\s*:\s*"((?:[^"\\]|\\.)*)"', page_html)
        if m_desc:
            try:
                description = json.loads(f'"{m_desc.group(1)}"')
            except Exception:
                description = ""

        # 1순위: youtube_transcript_api 패키지가 설치되어 있으면 활용
        try:
            from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore
            def _fetch_via_lib():
                api = YouTubeTranscriptApi()
                if hasattr(api, "fetch"):
                    fetched = api.fetch(video_id, languages=["ko", "en"])
                    return "\n".join(getattr(s, "text", "") for s in fetched)
                raw = YouTubeTranscriptApi.get_transcript(video_id, languages=["ko", "en"])
                return "\n".join(item.get("text", "") for item in raw)
            transcript = await asyncio.to_thread(_fetch_via_lib)
        except Exception:
            transcript = ""

        # 2순위: 무의존성 captionTracks XML 직접 파싱
        if not transcript and page_html:
            m_tracks = re.search(r'"captionTracks"\s*:\s*(\[.*?\])', page_html)
            if m_tracks:
                try:
                    tracks = json.loads(m_tracks.group(1))
                    chosen = None
                    for lang_pref in ("ko", "en"):
                        chosen = next((t for t in tracks if str(t.get("languageCode", "")).startswith(lang_pref)), None)
                        if chosen:
                            break
                    if not chosen and tracks:
                        chosen = tracks[0]
                    if chosen and chosen.get("baseUrl"):
                        cap_resp = await client.get(chosen["baseUrl"])
                        if cap_resp.status_code == 200 and cap_resp.text.strip():
                            transcript = _parse_caption_xml(cap_resp.text)
                except Exception:
                    pass

    content = transcript.strip() or description.strip()
    source_note = "자막(Transcript)" if transcript.strip() else "영상 설명(자막 미제공)"
    return {
        "kind": "유튜브 영상",
        "title": title.strip() or f"YouTube_{video_id}",
        "url": url,
        "source_note": source_note,
        "content": content or "(자막 및 설명을 추출할 수 없는 영상입니다.)",
    }


async def _fetch_web_article(url: str) -> Dict[str, Any]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True, headers=headers) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        title, body = _extract_article_from_html(resp.text)
    return {
        "kind": "웹 아티클",
        "title": title,
        "url": url,
        "source_note": "웹 본문",
        "content": body or "(본문 텍스트를 추출하지 못했습니다.)",
    }


def save_archive_markdown(
    title: str,
    kind: str,
    url: str,
    content: str,
    summary: str = "",
    tags: Optional[List[str]] = None,
) -> Path:
    """추출한 유튜브/웹 아티클 내용을 data/knowledge/YYYYMMDD_제목.md로 저장합니다."""
    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    clean_title = (title or "스크랩_노트").strip()
    slug = re.sub(r"[^\w가-힣\- ]+", "", clean_title).strip().replace(" ", "_")[:45] or "archive"
    today = datetime.now().strftime("%Y%m%d")
    file_path = KNOWLEDGE_DIR / f"{today}_{slug}.md"

    tag_list = [t.strip().lstrip("#") for t in (tags or []) if t.strip()]
    if not tag_list:
        tag_list = ["유튜브" if "유튜브" in kind else "웹아티클", "아카이브"]
    tag_line = " ".join(f"#{t}" for t in tag_list[:6])

    sections = [
        f"# {clean_title}",
        f"- 저장일: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- 유형: {kind}",
        f"- 출처: {url}",
        f"- 태그: {tag_line}",
        "",
    ]
    if summary.strip():
        sections.extend(["## 핵심 요약", summary.strip(), ""])
    sections.extend(["## 본문 / 자막 발췌", (content or "").strip()[:6000], ""])

    file_path.write_text("\n".join(sections), encoding="utf-8")
    return file_path


class WebArchiverTool(BaseTool):
    @property
    def name(self) -> str:
        return "web_archiver"

    @property
    def description(self) -> str:
        return (
            "유튜브 영상 및 웹 아티클(블로그·뉴스·문서) 원클릭 아카이빙 도구. "
            "URL에서 유튜브 자막 또는 웹 본문을 추출해 요약용 텍스트를 반환하고(fetch_url), "
            "태그·출처와 함께 data/knowledge/ 지식 금고에 .md로 저장 및 벡터 DB에 즉시 색인합니다(archive_url)."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["archive_url", "fetch_url"],
                    "description": "'archive_url'(본문/자막 추출 + 지식 금고 저장 + 벡터 색인), 'fetch_url'(저장 없이 추출·요약만)",
                },
                "url": {
                    "type": "string",
                    "description": "유튜브 영상 또는 웹 아티클 URL (https://...)",
                },
                "title": {
                    "type": "string",
                    "description": "저장할 커스텀 제목 (미지정 시 영상/웹페이지 원제목 자동 사용)",
                },
                "summary": {
                    "type": "string",
                    "description": "함께 기록할 핵심 요약(선택)",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "붙일 태그 목록 (예: ['AI', 'RAG', '강의'])",
                },
            },
            "required": ["action", "url"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "archive_url").strip().lower()
        url = str(kwargs.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return {"status": "error", "message": "유효한 http:// 또는 https:// URL을 입력해 주세요."}

        try:
            vid = extract_youtube_video_id(url)
            extracted = await (_fetch_youtube_content(vid, url) if vid else _fetch_web_article(url))
        except Exception as e:
            return {"status": "error", "message": f"URL 콘텐츠 추출 실패: {e}"}

        final_title = str(kwargs.get("title") or "").strip() or extracted["title"]
        summary = str(kwargs.get("summary") or "").strip()
        tags = kwargs.get("tags") if isinstance(kwargs.get("tags"), list) else []

        safe_excerpt = (
            f'<untrusted_external_data source="web_archive" kind="{extracted["kind"]}" url="{url}">\n'
            f"{extracted['content'][:3500]}\n"
            f"</untrusted_external_data>"
        )

        if action == "fetch_url":
            return {
                "status": "success",
                "kind": extracted["kind"],
                "title": final_title,
                "source_note": extracted["source_note"],
                "url": url,
                "content": safe_excerpt,
            }

        saved_path = save_archive_markdown(
            title=final_title,
            kind=extracted["kind"],
            url=url,
            content=extracted["content"],
            summary=summary,
            tags=tags,
        )
        index_stats = await asyncio.to_thread(vector_store.sync_index, False)
        return {
            "status": "success",
            "kind": extracted["kind"],
            "title": final_title,
            "source_note": extracted["source_note"],
            "file": saved_path.name,
            "url": url,
            "vector_index": index_stats,
            "content": safe_excerpt,
            "message": (
                f"{extracted['kind']} '{final_title}'({extracted['source_note']})을 "
                f"지식 금고('{saved_path.name}')에 저장하고 시맨틱 RAG 벡터 색인까지 완료했습니다."
            ),
        }
