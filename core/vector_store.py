"""
core/vector_store.py
로컬 SQLite + NumPy 기반 하이브리드 시맨틱 벡터 DB (Hybrid Semantic RAG Engine)
- data/knowledge/ 폴더의 .md, .txt, .pdf 파일을 문단 단위로 청킹하고,
  Gemini Embedding API로 벡터 임베딩을 생성해 data/knowledge_vectors.db(SQLite)에 영구 캐싱합니다.
- 파일 수정 시각(mtime)·크기 기반 증분 색인(Incremental Indexing)으로 변경된 파일만 임베딩합니다.
- 검색 시 코사인 유사도(의미 검색 72%) + 키워드 매칭(정확도 보정 28%)을 결합한 하이브리드 랭킹을 수행합니다.
- API 오프라인/오류 시 자동으로 로컬 키워드 검색으로 무중단 폴백합니다.
"""

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from core.config import settings


PROJECT_ROOT = Path(__file__).resolve().parent.parent
KNOWLEDGE_DIR = PROJECT_ROOT / "data" / "knowledge"
VECTOR_DB_PATH = PROJECT_ROOT / "data" / "knowledge_vectors.db"

EMBEDDING_MODELS = ("gemini-embedding-001", "text-embedding-004")
SUPPORTED_EXTS = (".md", ".txt", ".pdf")


def read_document_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".md", ".txt"):
        try:
            return path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return ""
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            return "\n\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception:
            return ""
    return ""


def chunk_text_smart(text: str, max_chars: int = 550, overlap: int = 80) -> List[str]:
    """빈 줄(문단) 경계를 존중하면서 max_chars 단위로 오버랩 청킹합니다."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text or "") if len(p.strip()) >= 15]
    chunks: List[str] = []
    buf = ""

    for para in paragraphs:
        if len(para) > max_chars:
            if buf:
                chunks.append(buf.strip())
                buf = ""
            start = 0
            while start < len(para):
                end = start + max_chars
                piece = para[start:end].strip()
                if len(piece) >= 15:
                    chunks.append(piece)
                if end >= len(para):
                    break
                start = max(start + 1, end - overlap)
            continue

        if not buf:
            buf = para
        elif len(buf) + 2 + len(para) <= max_chars:
            buf = buf + "\n\n" + para
        else:
            chunks.append(buf.strip())
            tail = buf[-overlap:].strip() if overlap > 0 and len(buf) > overlap else ""
            buf = (tail + "\n" + para).strip() if tail and len(tail) + 1 + len(para) <= max_chars else para

    if buf.strip():
        chunks.append(buf.strip())
    return chunks


def tokenize_korean_english(text: str) -> List[str]:
    return re.findall(r"[가-힣a-zA-Z0-9_]{2,}", (text or "").lower())


def keyword_relevance(query_tokens: List[str], content: str) -> float:
    """0.0 ~ 1.0 범위의 정규화된 키워드 매칭 점수를 계산합니다."""
    if not query_tokens:
        return 0.0
    c_low = content.lower()
    c_tokens = set(tokenize_korean_english(c_low))
    q_set = set(query_tokens)
    exact_hits = len(q_set & c_tokens)
    substr_hits = sum(1 for qt in q_set if qt in c_low)
    raw = (exact_hits * 2.0 + substr_hits * 1.0) / (len(q_set) * 3.0)
    return min(1.0, raw)


class LocalVectorStore:
    def __init__(self, knowledge_dir: Path = KNOWLEDGE_DIR, db_path: Path = VECTOR_DB_PATH):
        self.knowledge_dir = knowledge_dir
        self.db_path = db_path
        self._active_model: Optional[str] = None
        self._client = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS files (
                    rel_path TEXT PRIMARY KEY,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rel_path TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    embedding BLOB,
                    dim INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(rel_path)")

    def _get_genai_client(self):
        if self._client is not None:
            return self._client
        api_key = (settings.GEMINI_API_KEY or "").strip()
        if not api_key or api_key == "your_gemini_api_key_here":
            return None
        try:
            from google import genai
            self._client = genai.Client(api_key=api_key)
            return self._client
        except Exception:
            return None

    def _embed_texts(self, texts: List[str]) -> Optional[List[np.ndarray]]:
        """Gemini Embedding API로 텍스트 리스트를 정규화된 float32 벡터로 변환합니다."""
        if not texts:
            return []
        client = self._get_genai_client()
        if client is None:
            return None

        models_to_try = [self._active_model] + [m for m in EMBEDDING_MODELS if m != self._active_model] if self._active_model else list(EMBEDDING_MODELS)

        for model_name in models_to_try:
            try:
                all_vecs: List[np.ndarray] = []
                # 배치당 32개씩 안전 분할 임베딩
                for i in range(0, len(texts), 32):
                    batch = texts[i:i + 32]
                    resp = client.models.embed_content(model=model_name, contents=batch)
                    embeddings = getattr(resp, "embeddings", None) or []
                    if len(embeddings) != len(batch):
                        raise ValueError("임베딩 반환 개수 불일치")
                    for emb in embeddings:
                        arr = np.asarray(emb.values, dtype=np.float32)
                        norm = float(np.linalg.norm(arr))
                        if norm > 0:
                            arr = arr / norm
                        all_vecs.append(arr)
                self._active_model = model_name
                return all_vecs
            except Exception as e:
                print(f"[VectorStore Warning] 임베딩 모델 '{model_name}' 실패: {str(e)[:120]}")
                continue
        return None

    def sync_index(self, force: bool = False) -> Dict[str, Any]:
        """data/knowledge/ 폴더의 변경된 파일만 증분 색인합니다."""
        self.knowledge_dir.mkdir(parents=True, exist_ok=True)
        disk_files: Dict[str, Tuple[Path, float, int]] = {}
        for p in self.knowledge_dir.rglob("*"):
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS:
                rel = str(p.relative_to(self.knowledge_dir)).replace("\\", "/")
                st = p.stat()
                disk_files[rel] = (p, float(st.st_mtime), int(st.st_size))

        indexed_now = 0
        removed_now = 0
        embed_failed = 0

        with self._connect() as conn:
            existing = {
                row[0]: (float(row[1]), int(row[2]))
                for row in conn.execute("SELECT rel_path, mtime, size FROM files").fetchall()
            }

            # 삭제된 파일 정리
            for old_rel in set(existing.keys()) - set(disk_files.keys()):
                conn.execute("DELETE FROM chunks WHERE rel_path = ?", (old_rel,))
                conn.execute("DELETE FROM files WHERE rel_path = ?", (old_rel,))
                removed_now += 1

            # 신규 또는 수정된 파일 색인
            for rel, (path, mtime, size) in disk_files.items():
                prev = existing.get(rel)
                if not force and prev is not None and abs(prev[0] - mtime) < 0.01 and prev[1] == size:
                    # 임베딩이 비어 있는 기존 청크가 있는지 확인
                    null_cnt = conn.execute(
                        "SELECT COUNT(*) FROM chunks WHERE rel_path = ? AND (embedding IS NULL OR dim = 0)",
                        (rel,),
                    ).fetchone()[0]
                    if null_cnt == 0:
                        continue

                text = read_document_text(path)
                chunks = chunk_text_smart(text)
                conn.execute("DELETE FROM chunks WHERE rel_path = ?", (rel,))

                if not chunks:
                    conn.execute(
                        "INSERT OR REPLACE INTO files(rel_path, mtime, size, chunk_count, updated_at) VALUES (?, ?, ?, ?, ?)",
                        (rel, mtime, size, 0, datetime.now().isoformat(timespec="seconds")),
                    )
                    continue

                vectors = self._embed_texts(chunks)
                if vectors is None:
                    embed_failed += 1
                    for idx, ch in enumerate(chunks):
                        conn.execute(
                            "INSERT INTO chunks(rel_path, chunk_index, content, embedding, dim) VALUES (?, ?, ?, NULL, 0)",
                            (rel, idx, ch),
                        )
                else:
                    for idx, (ch, vec) in enumerate(zip(chunks, vectors)):
                        conn.execute(
                            "INSERT INTO chunks(rel_path, chunk_index, content, embedding, dim) VALUES (?, ?, ?, ?, ?)",
                            (rel, idx, ch, vec.tobytes(), int(vec.shape[0])),
                        )

                conn.execute(
                    "INSERT OR REPLACE INTO files(rel_path, mtime, size, chunk_count, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (rel, mtime, size, len(chunks), datetime.now().isoformat(timespec="seconds")),
                )
                indexed_now += 1

            total_files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            total_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            vectorized_chunks = conn.execute("SELECT COUNT(*) FROM chunks WHERE dim > 0").fetchone()[0]

        return {
            "indexed_files": indexed_now,
            "removed_files": removed_now,
            "total_files": total_files,
            "total_chunks": total_chunks,
            "vectorized_chunks": vectorized_chunks,
            "embedding_model": self._active_model or "offline_keyword",
            "embed_failed": embed_failed,
        }

    def hybrid_search(self, query: str, top_k: int = 4) -> Dict[str, Any]:
        """증분 색인 후 시맨틱(벡터) + 키워드 하이브리드 검색을 수행합니다."""
        clean_query = (query or "").strip()
        if not clean_query:
            return {"mode": "empty", "matches": []}

        self.sync_index(force=False)
        q_tokens = tokenize_korean_english(clean_query)
        q_vec_list = self._embed_texts([clean_query])
        q_vec = q_vec_list[0] if q_vec_list else None

        with self._connect() as conn:
            rows = conn.execute("SELECT rel_path, content, embedding, dim FROM chunks").fetchall()

        if not rows:
            return {"mode": "empty", "matches": []}

        use_semantic = q_vec is not None
        q_dim = int(q_vec.shape[0]) if q_vec is not None else 0

        scored: List[Tuple[float, float, float, str, str]] = []
        for rel_path, content, emb_blob, dim in rows:
            kw_sc = keyword_relevance(q_tokens, content)
            sem_sc = 0.0
            if use_semantic and emb_blob and int(dim or 0) == q_dim:
                vec = np.frombuffer(emb_blob, dtype=np.float32)
                sem_sc = max(0.0, float(np.dot(vec, q_vec)))

            if use_semantic and emb_blob and int(dim or 0) == q_dim:
                final_sc = 0.72 * sem_sc + 0.28 * kw_sc
                # 의미 점수가 너무 낮고 키워드도 전혀 안 겹치면 노이즈 제외
                if final_sc >= 0.30 or kw_sc >= 0.25:
                    scored.append((final_sc, sem_sc, kw_sc, rel_path, content[:650]))
            else:
                if kw_sc > 0:
                    scored.append((kw_sc, 0.0, kw_sc, rel_path, content[:650]))

        scored.sort(key=lambda x: x[0], reverse=True)
        matches = [
            {
                "source": fname,
                "score": round(final_sc, 3),
                "semantic_score": round(sem_sc, 3),
                "keyword_score": round(kw_sc, 3),
                "excerpt": excerpt,
            }
            for final_sc, sem_sc, kw_sc, fname, excerpt in scored[:top_k]
        ]

        return {
            "mode": "hybrid_semantic" if use_semantic else "keyword_fallback",
            "embedding_model": self._active_model or "keyword_only",
            "matches": matches,
        }

    def extract_tags_from_text(self, text: str, max_tags: int = 5) -> List[str]:
        """마크다운 내 #해시태그를 우선 추출하고, 없으면 핵심 키워드 상위 N개를 자동 태깅합니다."""
        raw_tags = re.findall(r"(?:^|[\s,(])#([가-힣a-zA-Z0-9_-]{2,20})", text or "")
        cleaned: List[str] = []
        seen = set()
        for t in raw_tags:
            low = t.lower()
            if low not in seen:
                seen.add(low)
                cleaned.append(t)
        if len(cleaned) >= 2:
            return cleaned[:max_tags]

        stopwords = {
            "저장일", "유형", "출처", "태그", "핵심", "요약", "본문", "자막", "발췌",
            "합니다", "입니다", "있습니다", "합니다", "하는", "되는", "위해", "대한",
            "http", "https", "www", "com", "youtu", "youtube", "readme", "md",
        }
        freq: Dict[str, int] = {}
        for tok in tokenize_korean_english(text):
            if tok in stopwords or tok.isdigit() or len(tok) < 2:
                continue
            freq[tok] = freq.get(tok, 0) + 1
        top_kws = [k for k, _ in sorted(freq.items(), key=lambda x: x[1], reverse=True)]
        for kw in top_kws:
            if kw not in seen:
                seen.add(kw)
                cleaned.append(kw)
            if len(cleaned) >= max_tags:
                break
        return cleaned[:max_tags]

    def build_knowledge_graph(self, min_similarity: float = 0.45) -> Dict[str, Any]:
        """지식 금고 전체 문서를 노드(문서)와 엣지(의미 유사도·공통 태그) 그래프로 구축합니다."""
        self.sync_index(force=False)
        with self._connect() as conn:
            file_rows = conn.execute(
                "SELECT rel_path, chunk_count, updated_at FROM files ORDER BY updated_at DESC"
            ).fetchall()
            chunk_rows = conn.execute(
                "SELECT rel_path, content, embedding, dim FROM chunks ORDER BY rel_path, chunk_index"
            ).fetchall()

        chunks_by_file: Dict[str, List[Tuple[str, Optional[bytes], int]]] = {}
        for rel_path, content, emb_blob, dim in chunk_rows:
            chunks_by_file.setdefault(rel_path, []).append((content, emb_blob, int(dim or 0)))

        nodes: List[Dict[str, Any]] = []
        doc_vecs: Dict[str, Optional[np.ndarray]] = {}
        doc_tags: Dict[str, List[str]] = {}

        for rel_path, chunk_count, updated_at in file_rows:
            file_chunks = chunks_by_file.get(rel_path, [])
            full_text = "\n\n".join(c[0] for c in file_chunks)
            if not full_text:
                disk_path = self.knowledge_dir / rel_path
                full_text = read_document_text(disk_path) if disk_path.exists() else ""

            tags = self.extract_tags_from_text(full_text)
            doc_tags[rel_path] = tags

            # 문서 대표 벡터 = 청크 벡터 평균 후 L2 정규화
            vecs = []
            expected_dim = None
            for _, blob, dim in file_chunks:
                if blob and dim > 0:
                    if expected_dim is None:
                        expected_dim = dim
                    if dim == expected_dim:
                        vecs.append(np.frombuffer(blob, dtype=np.float32))
            if vecs:
                mean_vec = np.mean(np.stack(vecs, axis=0), axis=0)
                norm = float(np.linalg.norm(mean_vec))
                doc_vecs[rel_path] = (mean_vec / norm) if norm > 0 else None
            else:
                doc_vecs[rel_path] = None

            label = Path(rel_path).stem
            nodes.append({
                "id": rel_path,
                "label": label,
                "tags": tags,
                "chunk_count": int(chunk_count or 0),
                "updated_at": updated_at,
                "preview": full_text[:450].strip() or "(내용 없음)",
            })

        edges: List[Dict[str, Any]] = []
        n = len(nodes)
        for i in range(n):
            a = nodes[i]["id"]
            va = doc_vecs.get(a)
            ta = {t.lower() for t in doc_tags.get(a, [])}
            for j in range(i + 1, n):
                b = nodes[j]["id"]
                vb = doc_vecs.get(b)
                tb = {t.lower() for t in doc_tags.get(b, [])}

                shared = sorted(ta & tb)
                sem = 0.0
                if va is not None and vb is not None and va.shape == vb.shape:
                    sem = max(0.0, float(np.dot(va, vb)))

                tag_weight = min(1.0, len(shared) * 0.35)
                weight = round(max(sem, tag_weight), 3)
                if sem >= min_similarity or len(shared) >= 1:
                    reasons = []
                    if shared:
                        reasons.append("공통 태그: " + ", ".join(f"#{t}" for t in shared[:3]))
                    if sem >= min_similarity:
                        reasons.append(f"의미 유사도 {int(sem * 100)}%")
                    edges.append({
                        "source": a,
                        "target": b,
                        "weight": weight,
                        "semantic": round(sem, 3),
                        "shared_tags": shared,
                        "reason": " · ".join(reasons),
                    })

        return {
            "nodes": nodes,
            "edges": edges,
            "stats": {
                "node_count": len(nodes),
                "edge_count": len(edges),
                "embedding_model": self._active_model or "keyword_only",
            },
        }

    def find_related_notes(self, source_file: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """특정 노트와 태그·의미 유사도가 높은 연관 과거 노트를 최대 top_k건 추천합니다."""
        graph = self.build_knowledge_graph()
        rel_edges = []
        for e in graph["edges"]:
            if e["source"] == source_file:
                rel_edges.append((e["weight"], e["target"], e["reason"]))
            elif e["target"] == source_file:
                rel_edges.append((e["weight"], e["source"], e["reason"]))
        rel_edges.sort(key=lambda x: x[0], reverse=True)
        return [
            {"file": target, "score": weight, "reason": reason}
            for weight, target, reason in rel_edges[:top_k]
        ]


vector_store = LocalVectorStore()
