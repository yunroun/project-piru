"""
tools/plugins/local_knowledge_tool.py
[Track 1 동적 스킬] 개인 학습 노트 · PDF 로컬 지식 금고 하이브리드 시맨틱 RAG 플러그인
- data/knowledge/ 폴더의 마크다운(.md), 텍스트(.txt), PDF(.pdf) 문서를
  SQLite 벡터 DB(core/vector_store.py)에 증분 색인하고,
  의미 유사도(Gemini Embedding) + 키워드 매칭 하이브리드 검색으로 가장 정확한 문단과 출처를 반환합니다.
"""

import asyncio
import re
from datetime import datetime
from typing import Dict, Any

from core.vector_store import KNOWLEDGE_DIR, vector_store
from tools.base import BaseTool


class LocalKnowledgeTool(BaseTool):
    def __init__(self):
        super().__init__()
        KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
        readme = KNOWLEDGE_DIR / "README.md"
        if not readme.exists():
            readme.write_text(
                "# 피루 개인 지식 금고 (Local Knowledge Vault)\n\n"
                "이 폴더에 컴활·전공 정리 노트(`.md`, `.txt`)나 논문/강의자료(`.pdf`)를 넣어두시면,\n"
                "피루에게 \"내 노트에서 OO 개념 찾아줘\"라고 물었을 때 하이브리드 시맨틱 RAG로 검색해 답변합니다.\n",
                encoding="utf-8",
            )

    @property
    def name(self) -> str:
        return "local_knowledge"

    @property
    def description(self) -> str:
        return (
            "사용자의 로컬 학습 노트·강의자료·PDF 폴더(data/knowledge/)를 하이브리드 시맨틱 RAG(벡터 의미 검색 + 키워드 검색)로 조회·연관 노트 추천·지식 그래프 확인하거나 새 요약 노트를 저장합니다.\n"
            "- action='search', query='검색 키워드/자연어 질문': 의미가 가장 유사한 문단, 출처, 연관 과거 노트 추천 반환\n"
            "- action='list': 현재 지식 금고에 등록된 문서 목록 반환\n"
            "- action='save_note', title='제목', content='마크다운 요약 본문', source_url='원본URL(선택)': .md 노트 저장, 벡터 색인 및 연관 노트 추천\n"
            "- action='graph': 지식 금고 태그·문서 연결 그래프 통계 및 웹 그래프 뷰어 링크(`/knowledge/graph`) 반환\n"
            "- action='reindex': 전체 문서 벡터 인덱스 강제 재구축 및 통계 확인"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search", "list", "save_note", "graph", "reindex"],
                    "description": "'search'(시맨틱+키워드 검색), 'list'(목록), 'save_note'(노트 저장), 'graph'(지식 그래프 통계/링크), 'reindex'(벡터 색인 갱신)",
                },
                "query": {
                    "type": "string",
                    "description": "action='search'일 때 찾을 자연어 질문 또는 핵심 키워드",
                },
                "title": {
                    "type": "string",
                    "description": "action='save_note'일 때 저장할 노트 제목",
                },
                "content": {
                    "type": "string",
                    "description": "action='save_note'일 때 저장할 마크다운 본문 내용",
                },
                "source_url": {
                    "type": "string",
                    "description": "action='save_note'일 때 원본 유튜브/웹 링크 (선택)",
                },
                "top_k": {
                    "type": "integer",
                    "description": "반환할 최대 관련 문단 수 (기본 4)",
                },
            },
            "required": ["action"],
        }

    async def execute(
        self,
        action: str = "search",
        query: str = "",
        title: str = "",
        content: str = "",
        source_url: str = "",
        top_k: int = 4,
        **kwargs,
    ) -> Dict[str, Any]:
        act = (action or "search").lower().strip()

        if act == "save_note":
            clean_title = (title or "요약노트").strip()
            safe_slug = re.sub(r"[^\w가-힣\- ]+", "", clean_title).strip().replace(" ", "_")[:40] or "note"
            today = datetime.now().strftime("%Y%m%d")
            file_path = KNOWLEDGE_DIR / f"{today}_{safe_slug}.md"
            src_line = f"\n- 출처: {source_url.strip()}\n" if source_url else "\n"
            md_body = (
                f"# {clean_title}\n"
                f"- 저장일: {datetime.now().strftime('%Y-%m-%d %H:%M')}{src_line}\n"
                f"{(content or '').strip()}\n"
            )
            file_path.write_text(md_body, encoding="utf-8")
            index_stats = await asyncio.to_thread(vector_store.sync_index, False)
            related = await asyncio.to_thread(vector_store.find_related_notes, file_path.name, 3)
            return {
                "status": "success",
                "file": file_path.name,
                "vector_index": index_stats,
                "related_notes": related,
                "message": (
                    f"지식 금고에 '{file_path.name}' 노트를 저장하고 벡터 색인까지 완료했습니다. "
                    f"(연관 과거 노트 {len(related)}건 발견)"
                ),
            }

        if act == "graph":
            graph = await asyncio.to_thread(vector_store.build_knowledge_graph)
            stats = graph["stats"]
            return {
                "status": "success",
                "stats": stats,
                "viewer_url": "http://127.0.0.1:8088/knowledge/graph",
                "top_edges": graph["edges"][:6],
                "message": (
                    f"지식 금고 그래프 현황: 문서 {stats['node_count']}개, 연결선 {stats['edge_count']}개. "
                    f"웹 브라우저에서 http://127.0.0.1:8088/knowledge/graph 로 접속하시면 인터랙티브 지식 그래프를 보실 수 있습니다."
                ),
            }

        if act == "reindex":
            stats = await asyncio.to_thread(vector_store.sync_index, True)
            return {
                "status": "success",
                "stats": stats,
                "message": (
                    f"지식 금고 벡터 DB 재색인을 완료했습니다. "
                    f"(문서 {stats['total_files']}개 · 청크 {stats['total_chunks']}개 · 벡터화 {stats['vectorized_chunks']}개 · 모델: {stats['embedding_model']})"
                ),
            }

        if act == "list":
            files = [
                str(p.relative_to(KNOWLEDGE_DIR)).replace("\\", "/")
                for p in KNOWLEDGE_DIR.rglob("*")
                if p.is_file() and p.suffix.lower() in (".md", ".txt", ".pdf")
            ]
            return {
                "status": "success",
                "folder": str(KNOWLEDGE_DIR),
                "files": files,
                "message": f"지식 금고에 총 {len(files)}개의 문서가 있습니다: {', '.join(files) if files else '(비어 있음)'}",
            }

        k = max(1, min(int(top_k or 4), 8))
        search_res = await asyncio.to_thread(vector_store.hybrid_search, query, k)
        matches = search_res.get("matches", [])
        mode = search_res.get("mode", "hybrid_semantic")
        if not matches:
            return {
                "status": "empty",
                "query": query,
                "search_mode": mode,
                "message": f"'{query}'와 관련된 내용을 data/knowledge/ 노트에서 찾지 못했습니다.",
                "matches": [],
            }
        related = await asyncio.to_thread(vector_store.find_related_notes, matches[0]["source"], 3)
        return {
            "status": "success",
            "query": query,
            "search_mode": mode,
            "embedding_model": search_res.get("embedding_model"),
            "matches": matches,
            "related_notes": related,
            "message": f"개인 지식 금고에서 관련 문단 {len(matches)}건(연관 노트 {len(related)}건)을 찾았습니다 (검색 모드: {mode}).",
        }
