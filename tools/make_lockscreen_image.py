"""피루 잠금화면 이미지 만들기 — 부팅 셸 인트로의 첫 장면(가운데에서 눈 감고 대기)을 PNG로 저장.

로그인 직후 부팅 셸은 이 장면과 같은 구도에서 시작해 눈을 뜨므로,
이 이미지를 Windows 잠금화면 배경으로 지정하면 잠금화면 → 로그인 → 인사가 한 장면처럼 이어집니다.

사용:
    python tools/make_lockscreen_image.py               # 현재 모니터 해상도·배율로 생성
    python tools/make_lockscreen_image.py --out D:\\a.png --width 1920 --height 1080 --scale 1

※ 이 스크립트는 이미지 파일만 만듭니다. 잠금화면 지정은 직접
   설정 > 개인 설정 > 잠금 화면 > '사진' 에서 해 주세요 (시스템 설정·레지스트리는 건드리지 않음).
※ 로컬(127.0.0.1) 임시 서버와 헤드리스 Edge만 사용하며, 외부 전송·음성 합성·data/ 쓰기가 없습니다.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = Path.home() / "Pictures" / "Piru" / "piru_lockscreen.png"


def screen_metrics() -> tuple[int, int, float]:
    """(물리 가로, 물리 세로, 배율). Windows 가 아니거나 실패하면 1920x1080@1."""
    if os.name != "nt":
        return 1920, 1080, 1.0
    try:
        user32 = ctypes.windll.user32
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        except (AttributeError, OSError):
            user32.SetProcessDPIAware()
        width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        dpi = user32.GetDpiForSystem() if hasattr(user32, "GetDpiForSystem") else 96
        if width > 0 and height > 0:
            return width, height, max(1.0, dpi / 96)
    except (AttributeError, OSError):
        pass
    return 1920, 1080, 1.0


def start_preview_server() -> tuple[str, object]:
    """미리보기 라우터만 띄운 로컬 임시 서버. 인사 음성 캐시는 빈 임시 폴더를 가리킴 (합성·호출 없음)."""
    import uvicorn
    from fastapi import FastAPI

    from core.boot_shell_ui import create_boot_shell_router

    cache_dir = Path(tempfile.mkdtemp(prefix="piru-lock-"))
    app = FastAPI()
    app.include_router(create_boot_shell_router(preview_key="lockscreen-capture", greeting_cache=cache_dir / "greeting.cache"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{sock.getsockname()[1]}", server


def capture(out: Path, width: int, height: int, scale: float) -> Path:
    from tools.boot_shell import edge_path

    try:
        edge = edge_path()
    except FileNotFoundError:
        raise SystemExit("Microsoft Edge 를 찾지 못했습니다.") from None
    css_w, css_h = round(width / scale), round(height / scale)
    base, server = start_preview_server()
    out.parent.mkdir(parents=True, exist_ok=True)
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    debug_port = probe.getsockname()[1]
    probe.close()
    try:
        with tempfile.TemporaryDirectory(prefix="piru-edge-lock-", ignore_cleanup_errors=True) as profile:
            # 가상 시간(--screenshot)으로는 애니메이션 프레임이 돌지 않아 감은 눈이 그려지지 않으므로,
            # 로컬 DevTools 프로토콜로 실제 렌더링이 끝난 화면을 찍는다.
            browser = subprocess.Popen(
                [str(edge), "--headless=new", "--hide-scrollbars", "--mute-audio", "--no-first-run",
                 f"--remote-debugging-port={debug_port}", f"--user-data-dir={profile}",
                 f"--window-size={css_w},{css_h}", f"--force-device-scale-factor={scale:g}", "about:blank"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                png = asyncio.run(asyncio.wait_for(
                    _cdp_capture(debug_port, f"{base}/boot-shell#lockscreen", css_w, css_h, scale), timeout=60))
            finally:
                browser.terminate()
                try:
                    browser.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    browser.kill()
    finally:
        server.should_exit = True
    out.write_bytes(png)
    return out


async def _cdp_capture(port: int, url: str, css_w: int, css_h: int, scale: float) -> bytes:
    import httpx
    import websockets

    page = None
    for _ in range(100):
        try:
            targets = httpx.get(f"http://127.0.0.1:{port}/json", trust_env=False, timeout=2).json()
            page = next((t for t in targets if t.get("type") == "page"), None)
            if page:
                break
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.2)
    if not page:
        raise SystemExit("헤드리스 Edge 에 연결하지 못했습니다.")
    async with websockets.connect(page["webSocketDebuggerUrl"], max_size=100_000_000) as ws:
        counter = 0

        async def call(method: str, **params):
            nonlocal counter
            counter += 1
            await ws.send(json.dumps({"id": counter, "method": method, "params": params}))
            while True:
                message = json.loads(await ws.recv())
                if message.get("id") == counter:
                    if "error" in message:
                        raise SystemExit(f"캡처 오류: {message['error'].get('message')}")
                    return message.get("result", {})

        await call("Emulation.setDeviceMetricsOverride", width=css_w, height=css_h, deviceScaleFactor=scale, mobile=False)
        await call("Page.navigate", url=url)
        ready = "!!(document.body && document.body.dataset.introReady && document.querySelector('.avatar canvas, .avatar svg'))"
        for _ in range(100):
            result = await call("Runtime.evaluate", expression=ready, returnByValue=True)
            if result.get("result", {}).get("value"):
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(1.5)  # 페이드인(.7s)과 감은 눈 그리기가 끝날 때까지
        shot = await call("Page.captureScreenshot", format="png")
        return base64.b64decode(shot["data"])


def main(argv: list[str] | None = None) -> int:
    phys_w, phys_h, phys_scale = screen_metrics()
    parser = argparse.ArgumentParser(description="피루 잠금화면 이미지(눈 감고 가운데 대기) 생성")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"저장 경로 (기본 {DEFAULT_OUT})")
    parser.add_argument("--width", type=int, default=phys_w, help="물리 픽셀 가로 (기본: 현재 모니터)")
    parser.add_argument("--height", type=int, default=phys_h, help="물리 픽셀 세로 (기본: 현재 모니터)")
    parser.add_argument("--scale", type=float, default=phys_scale, help="화면 배율 (150%% → 1.5, 기본: 현재 설정)")
    args = parser.parse_args(argv)
    if args.width < 320 or args.height < 240 or not 0.5 <= args.scale <= 4:
        parser.error("해상도 또는 배율 값이 올바르지 않습니다.")
    path = capture(args.out.expanduser().resolve(), args.width, args.height, args.scale)
    print(f"저장했습니다: {path}  ({args.width}x{args.height}, 배율 {args.scale:g})")
    print("설정 > 개인 설정 > 잠금 화면 > '잠금 화면 개인 설정'을 '사진'으로 바꾸고 이 파일을 선택하세요.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
