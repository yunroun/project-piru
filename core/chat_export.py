"""
core/chat_export.py
[5-7] 대화 기록 PDF 변환: 설치된 Edge/Chrome 헤드리스 '--print-to-pdf'로 인쇄용 HTML을 PDF로 만듭니다.
(별도 PDF 라이브러리·한글 폰트 등록 없이 윈도우 기본 브라우저로 한글을 정확히 렌더링)
- 네트워크 접근 없음: 로컬 임시 HTML 파일만 렌더링, 임시 폴더는 즉시 삭제.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]
PDF_TIMEOUT_SEC = 45


def find_browser() -> Optional[str]:
    for p in BROWSER_CANDIDATES:
        if p and Path(p).exists():
            return p
    return shutil.which("msedge") or shutil.which("chrome")


def render_pdf(html_text: str) -> Optional[bytes]:
    """인쇄용 HTML → PDF 바이트. 브라우저가 없거나 실패하면 None."""
    browser = find_browser()
    if not browser:
        return None
    work = Path(tempfile.mkdtemp(prefix="piru_pdf_"))
    try:
        src = work / "chat.html"
        out = work / "chat.pdf"
        src.write_text(html_text, encoding="utf-8")
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--disable-extensions",
            f"--user-data-dir={work / 'profile'}",
            "--no-pdf-header-footer",
            f"--print-to-pdf={out}",
            src.as_uri(),
        ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=PDF_TIMEOUT_SEC,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.exists() and out.stat().st_size > 0:
            data = out.read_bytes()
            return data if data[:5] == b"%PDF-" else None
        return None
    except Exception as e:
        print(f"[ChatExport] PDF 변환 실패: {e}")
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)
