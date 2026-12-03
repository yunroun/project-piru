"""
tools/plugins/file_organizer_tool.py
[Track 1] 스마트 파일 · 다운로드 폴더 오거나이저 (미리보기 · 2단계 안전 승인 · 원클릭 되돌리기)
- 기본 대상: Windows 다운로드 폴더(~/Downloads) 또는 지정 폴더(바탕화면 등).
- 진행 중인 다운로드(.crdownload, .part, .tmp)와 시스템 폴더는 자동 보호합니다.
- action='preview': 이동 전 카테고리별 분류 미리보기(읽기 전용)
- action='organize': 2단계 안전 확인 게이트 승인 후 폴더별 일괄 정리 + 덮어쓰기 방지 + Undo 로그 저장
- action='undo_last': 직전 일괄 정리를 원래 위치로 즉시 되돌리기
"""

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
UNDO_LOG_FILE = PROJECT_ROOT / "data" / "last_file_organize_undo.json"

CATEGORY_MAP: Dict[str, Tuple[str, ...]] = {
    "문서_PDF": (".pdf", ".doc", ".docx", ".hwp", ".hwpx", ".ppt", ".pptx", ".xls", ".xlsx", ".txt", ".md", ".csv"),
    "이미지": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".heic", ".ico"),
    "압축파일": (".zip", ".7z", ".rar", ".tar", ".gz", ".bz2"),
    "설치파일": (".exe", ".msi", ".msix", ".apk", ".dmg"),
    "오디오_영상": (".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".mkv", ".mov", ".avi", ".webm"),
    "코드_데이터": (".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".html", ".css", ".sql", ".ipynb", ".yml", ".yaml"),
}

SKIP_EXTS = {".crdownload", ".part", ".tmp", ".lnk", ".ini"}
BLOCKED_ROOTS = ("c:\\windows", "c:\\program files", "c:\\program files (x86)", "c:\\programdata")


def classify_extension(ext: str) -> str:
    low = (ext or "").lower()
    for cat, exts in CATEGORY_MAP.items():
        if low in exts:
            return cat
    return "기타"


def resolve_target_dir(raw_path: str) -> Path:
    p = (raw_path or "").strip().strip('"')
    low = p.lower()
    if not p or low in ("downloads", "다운로드", "다운로드 폴더"):
        return Path.home() / "Downloads"
    if low in ("desktop", "바탕화면"):
        return Path.home() / "Desktop"
    if low in ("documents", "문서", "내 문서"):
        return Path.home() / "Documents"
    return Path(p).expanduser().resolve()


def is_safe_target_dir(target_dir: Path) -> bool:
    norm = str(target_dir.resolve()).lower()
    if len(norm) <= 3:  # 드라이브 루트(C:\ 등) 차단
        return False
    return not any(norm == b or norm.startswith(b + "\\") for b in BLOCKED_ROOTS)


def _unique_dest_path(dest: Path) -> Path:
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    idx = 1
    while True:
        cand = dest.with_name(f"{stem} ({idx}){suffix}")
        if not cand.exists():
            return cand
        idx += 1


def plan_organization(target_dir: Path, by_date: bool = False) -> List[Tuple[Path, Path, str]]:
    """이동할 (원본경로, 대상경로, 카테고리) 목록을 계산합니다."""
    plan: List[Tuple[Path, Path, str]] = []
    for item in sorted(target_dir.iterdir(), key=lambda x: x.name.lower()):
        if not item.is_file():
            continue
        if item.name.startswith(".") or item.suffix.lower() in SKIP_EXTS:
            continue
        cat = classify_extension(item.suffix)
        if by_date:
            ym = datetime.fromtimestamp(item.stat().st_mtime).strftime("%Y-%m")
            dest_dir = target_dir / ym / cat
        else:
            dest_dir = target_dir / cat
        plan.append((item, dest_dir / item.name, cat))
    return plan


class FileOrganizerTool(BaseTool):
    def __init__(self, undo_file: Path = UNDO_LOG_FILE):
        super().__init__()
        self.undo_file = undo_file

    @property
    def name(self) -> str:
        return "file_organizer"

    @property
    def description(self) -> str:
        return (
            "스마트 파일·다운로드 폴더 오거나이저 도구. "
            "다운로드(또는 지정) 폴더의 파일들을 확장자/날짜별로 분류 미리보기(preview), "
            "2단계 안전 승인 후 일괄 정리(organize), 직전 정리 원클릭 되돌리기(undo_last)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["preview", "organize", "undo_last"],
                    "description": "'preview'(분류 미리보기·이동 없음), 'organize'(일괄 정리 실행·안전 게이트 보호), 'undo_last'(직전 정리 되돌리기)",
                },
                "target_path": {
                    "type": "string",
                    "description": "정리할 폴더 경로 (기본값: 'Downloads', '바탕화면' 또는 절대경로 가능)",
                },
                "by_date": {
                    "type": "boolean",
                    "description": "true이면 'YYYY-MM/카테고리' 하위 폴더로 날짜별 분류 (기본 false: 카테고리별 분류)",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "preview").strip().lower()

        if action == "undo_last":
            if not self.undo_file.exists():
                return {"status": "empty", "message": "되돌릴 수 있는 최근 파일 정리 기록이 없습니다."}
            try:
                record = json.loads(self.undo_file.read_text(encoding="utf-8"))
                moves = record.get("moves") or []
            except Exception as e:
                return {"status": "error", "message": f"되돌리기 기록 읽기 실패: {e}"}

            restored = 0
            for mv in reversed(moves):
                src = Path(mv["src"])
                dst = Path(mv["dst"])
                if dst.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    final_src = _unique_dest_path(src)
                    shutil.move(str(dst), str(final_src))
                    restored += 1

            self.undo_file.unlink(missing_ok=True)
            return {
                "status": "success",
                "restored_count": restored,
                "message": f"직전 파일 정리를 되돌려 총 {restored}개 파일을 원래 위치로 복원했습니다.",
            }

        target_dir = resolve_target_dir(str(kwargs.get("target_path") or ""))
        by_date = bool(kwargs.get("by_date", False))

        if not target_dir.exists() or not target_dir.is_dir():
            return {"status": "error", "message": f"대상 폴더를 찾을 수 없습니다: {target_dir}"}
        if not is_safe_target_dir(target_dir):
            return {"status": "blocked", "message": f"시스템 보호 폴더({target_dir})는 안전을 위해 정리할 수 없습니다."}

        plan = plan_organization(target_dir, by_date=by_date)
        if not plan:
            return {
                "status": "empty",
                "target_dir": str(target_dir),
                "message": f"'{target_dir}' 폴더에 정리할 파일이 없습니다 (이미 깔끔한 상태입니다).",
            }

        summary: Dict[str, List[str]] = {}
        total_bytes = 0
        for src, _, cat in plan:
            summary.setdefault(cat, []).append(src.name)
            try:
                total_bytes += src.stat().st_size
            except OSError:
                pass

        breakdown = {
            cat: {"count": len(names), "samples": names[:5]}
            for cat, names in summary.items()
        }

        if action == "preview":
            return {
                "status": "success",
                "target_dir": str(target_dir),
                "by_date": by_date,
                "total_files": len(plan),
                "total_size_mb": round(total_bytes / (1024 * 1024), 2),
                "breakdown": breakdown,
                "message": (
                    f"'{target_dir}'에서 정리 대상 파일 {len(plan)}개({round(total_bytes / (1024 * 1024), 2)}MB)를 발견했습니다. "
                    f"이대로 정리를 진행할까요?"
                ),
            }

        if action == "organize":
            moved_records: List[Dict[str, str]] = []
            for src, dst, _ in plan:
                dst.parent.mkdir(parents=True, exist_ok=True)
                final_dst = _unique_dest_path(dst)
                shutil.move(str(src), str(final_dst))
                moved_records.append({"src": str(src), "dst": str(final_dst)})

            self.undo_file.parent.mkdir(parents=True, exist_ok=True)
            self.undo_file.write_text(
                json.dumps(
                    {
                        "timestamp": datetime.now().isoformat(timespec="seconds"),
                        "target_dir": str(target_dir),
                        "moves": moved_records,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            return {
                "status": "success",
                "target_dir": str(target_dir),
                "moved_count": len(moved_records),
                "breakdown": {cat: len(names) for cat, names in summary.items()},
                "message": (
                    f"'{target_dir}' 폴더의 파일 {len(moved_records)}개를 카테고리별로 일괄 정리했습니다. "
                    f"(원래대로 되돌리려면 '파일 정리 되돌려줘'라고 말씀해 주세요.)"
                ),
            }

        return {"status": "error", "message": f"지원하지 않는 파일 정리 작업입니다: {action}"}
