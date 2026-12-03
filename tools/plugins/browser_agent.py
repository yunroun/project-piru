"""
tools/plugins/browser_agent.py
피루의 만능 웹 브라우저 에이전트 (Web Browser Agent) 모듈입니다.
수십 개의 개별 정규식 파서 대신, 인간처럼 실제 브라우저(Playwright Chromium)를 띄워
네이버, 유튜브, X(트위터), 나무위키 등 어떤 사이트든 자바스크립트 렌더링 화면을
그대로 읽고 조작하는 통합 지능형 도구입니다.
"""

import asyncio
import re
import urllib.parse
from typing import Dict, Any
import httpx
from tools.base import BaseTool

class BrowserAgentTool(BaseTool):
    @property
    def name(self) -> str:
        return "browser_agent"

    @property
    def description(self) -> str:
        return (
            "만능 웹 브라우저 조작 및 실시간 화면 탐색 도구입니다. "
            "네이버 검색, 유튜브 영상/채널 확인, X(트위터) 트렌드, 나무위키, 날씨, 스포츠 순위 등 "
            "어떤 웹사이트든 인간처럼 직접 브라우저로 접속하여 최신 화면 텍스트를 정밀하게 읽어옵니다. "
            "URL 직접 방문 또는 검색어 조회가 모두 가능합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search_and_read", "open_url"],
                    "description": "수행할 작업: 'search_and_read'(검색 후 화면 읽기) 또는 'open_url'(특정 URL 직접 접속)"
                },
                "target": {
                    "type": "string",
                    "description": "검색어 또는 접속할 웹사이트 URL (예: '최신 AI 논문 트렌드', '오늘 뉴스', 'https://example.com')"
                },
                "visible": {
                    "type": "boolean",
                    "description": "사용자 노트북 화면에 브라우저 창을 실제로 띄워서 보여줄지 여부 (기본값: false, 백그라운드 조용히 실행)"
                }
            },
            "required": ["action", "target"]
        }

    def _clean_text(self, text: str) -> str:
        clean = re.sub(r'\s+', ' ', text)
        return clean.strip()

    async def _read_via_playwright(self, url: str, visible: bool = False) -> str:
        """Playwright 브라우저를 띄워 인간처럼 화면 텍스트 수집"""
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            # visible=True 이면 실제 브라우저 창이 뜸!
            browser = await p.chromium.launch(headless=not visible)
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                viewport={"width": 1280, "height": 800}
            )
            page = await context.new_page()
            
            try:
                # 페이지 접속 및 네트워크 안정화 대기
                await page.goto(url, wait_until="domcontentloaded", timeout=12000)
                await asyncio.sleep(1.0) # 동적 JS 렌더링 1초 대기
                
                # 전체 화면 텍스트 추출 (인간이 눈으로 보는 텍스트 그대로)
                body_text = await page.inner_text("body")
                title = await page.title()
                
                clean_body = self._clean_text(body_text)
                return f"[페이지 제목: {title}]\n{clean_body[:2500]}"
            finally:
                await browser.close()

    async def _read_via_http_fallback(self, url: str) -> str:
        """Playwright 미설치 환경 대비 초고속 경량 HTTP 백업 (script/style 완전 제거)"""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            raw_html = re.sub(r'<(script|style|noscript)[^>]*>[\s\S]*?</\1>', ' ', resp.text, flags=re.IGNORECASE)
            clean = re.sub(r'<[^>]+>', ' ', raw_html)
            clean = re.sub(r'&[a-zA-Z0-9#]+;', ' ', clean)
            return self._clean_text(clean)[:2500]

    async def execute(self, action: str, target: str, visible: bool = False, **kwargs) -> Dict[str, Any]:
        print(f"\n[BrowserAgent] 작업 시작: action='{action}', target='{target}', visible={visible}")
        
        target_url = target.strip()
        if action == "search_and_read" or not target_url.startswith("http"):
            encoded = urllib.parse.quote(target)
            target_url = f"https://search.naver.com/search.naver?query={encoded}"

        content = ""
        try:
            # 1순위: Playwright 브라우저 구동 시도
            content = await self._read_via_playwright(target_url, visible=visible)
            engine_used = "Playwright Chromium (실제 브라우저 렌더링 엔진)"
        except Exception as e:
            # Playwright 브라우저 바이너리가 없을 경우 안전하게 HTTP 백업 가동
            print(f"[BrowserAgent Notice] Playwright 백업 모드 가동 ({e})")
            content = await self._read_via_http_fallback(target_url)
            engine_used = "경량 HTTP 브라우징 엔진"

        return {
            "접속_URL": target_url,
            "탐색_엔진": engine_used,
            "화면_실측_데이터": content if content else "화면 데이터를 읽어오지 못했습니다.",
            "안내": (
                "위 데이터는 피루가 브라우저로 실제 웹 화면에 접속하여 눈으로 직접 읽어온 실측 텍스트입니다. "
                "사용자가 질문한 사실관계(순위, 채널명, 실시간 소식, 일정 등)를 화면 데이터에서 찾아 "
                "명확하고 정중하게 브리핑하십시오."
            )
        }
