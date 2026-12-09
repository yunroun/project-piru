"""피루에서 미디어 도구 CLI를 순서대로 실행합니다."""

import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from itertools import count
from pathlib import Path
from urllib.parse import urlsplit

from tools.base import BaseTool


_BUILD_ACTIONS = ("build_playlist", "thumbnail_only", "render_only")
_ACTIONS = (*_BUILD_ACTIONS, "list_history")
_STEPS = {
    "download": ("음원 다운로드", "youtube-mp3-downloader", 3600),
    "thumbnail": ("썸네일 생성", "thumbnail-generator", 120),
    "render": ("영상 렌더링", "video-maker", 7200),
}
_IMAGES = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif"}
_AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aif", ".aiff"}
_YOUTUBE_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*youtube\.com|youtu\.be")
_KST = timezone(timedelta(hours=9))
_PROTECTED_DATA = Path(__file__).resolve().parents[2] / "data"


@dataclass
class _Job:
    directory: Path
    python: Path
    scripts: dict[str, Path]
    image: Path
    title: str
    subtitle: str
    thumbnail: Path
    gap: float
    crossfade: float
    urls: list[str]
    tracks: list[dict]


class _CliError(Exception):
    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = detail


class MediaPipelineTool(BaseTool):
    name = "media_pipeline_tool"
    description = (
        "유튜브 URL과 로컬 커버 이미지로 J-POP 플레이리스트를 제작합니다. "
        "build_playlist는 MP3, 썸네일, MP4, 챕터를 생성합니다. thumbnail_only는 썸네일만, "
        "render_only는 기존 음원으로 MP4와 챕터를 생성합니다. "
        "list_history는 Playlist Studio에서 완성한 플레이리스트와 수록곡을 조회합니다."
    )
    mutating_actions = frozenset(("", *_BUILD_ACTIONS))
    SKILL_KEYWORDS = ("j-pop 플레이리스트", "제이팝 플레이리스트", "플레이리스트 제작", "썸네일 생성", "챕터 생성",
                      "플레이리스트 기록", "플레이리스트 이력", "지난 플레이리스트", "세트리스트", "수록곡")
    SKILL_INSTRUCTIONS = (
        "미디어 제작 요청에는 `media_pipeline_tool`을 사용하십시오. 전체 제작에는 YouTube URL, "
        "커버 이미지 경로와 제목이 필요합니다. 결과의 마크다운과 챕터를 전달하고 "
        "외부 데이터 격리 태그나 내부 JSON은 표시하지 마십시오. 제작 이력, 이전 수록곡 또는 "
        "중복곡을 피한 세트리스트를 요청하면 `list_history`로 기존 수록곡을 확인하십시오."
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(_ACTIONS), "default": "build_playlist"},
            "urls": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                     "description": "전체 제작에 사용할 YouTube 영상 또는 재생목록 URL"},
            "image_path": {"type": "string", "description": "로컬 커버 이미지 경로"},
            "title": {"type": "string", "description": "플레이리스트 제목 또는 렌더링 작업 폴더 이름"},
            "subtitle": {"type": "string", "description": "선택 사항인 썸네일 부제목"},
            "gap_sec": {"type": "number", "minimum": 0, "default": 1.5},
            "crossfade_sec": {"type": "number", "minimum": 0, "default": 0},
            "out_path": {"type": "string", "description": "썸네일 단독 생성 시 선택 출력 경로"},
            "audio_dir": {"type": "string", "description": "렌더링에 사용할 음원 폴더"},
            "tracks_json": {"type": "string", "description": "음원 폴더 대신 사용할 트랙 목록 JSON 경로"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10,
                      "description": "list_history에서 표시할 플레이리스트 수"},
            "query": {"type": "string", "description": "list_history에서 찾을 제목·부제목·곡명 또는 URL"},
        },
        "additionalProperties": False,
    }

    async def execute(self, **kwargs):
        action = kwargs.get("action", "build_playlist")
        stage = "input"
        job = None
        try:
            if action == "list_history":
                stage = "history"
                return await asyncio.to_thread(_list_history, kwargs.get("limit", 10), kwargs.get("query", ""))
            job = await asyncio.to_thread(_prepare, action, kwargs)
            manifest = job.directory / "tracks.json"
            tracks = job.tracks
            if action == "build_playlist":
                stage = "download"
                audio = job.directory / "audio"
                manifest = audio / "tracks.json"
                await _run(job, stage, "--out-dir", str(audio), "--json", "--", *job.urls)
                tracks = await asyncio.to_thread(_load_tracks, manifest, audio)
            elif action == "render_only":
                stage = "render"
                await asyncio.to_thread(manifest.write_text, json.dumps(tracks, ensure_ascii=False, indent=2), encoding="utf-8")

            if action != "render_only":
                stage = "thumbnail"
                await _run(job, stage, "--image", str(job.image), f"--title={job.title}",
                           f"--subtitle={job.subtitle}", "--out", str(job.thumbnail), "--json")
                await asyncio.to_thread(_existing_file, job.thumbnail, "생성된 썸네일")
                if action == "thumbnail_only":
                    return {"status": "success", "action": action, "thumbnail_path": str(job.thumbnail),
                            "message": f"## 썸네일 생성 완료\n\n- 썸네일 (1920×1080) `{job.thumbnail}`"}

            stage = "render"
            video = job.directory / "playlist.mp4"
            chapters = job.directory / "chapters.txt"
            image = job.thumbnail if action == "build_playlist" else job.image
            rendered = await _run(job, stage, "playlist", "--image", str(image), "--tracks", str(manifest),
                                  "--out", str(video), "--chapters-out", str(chapters), "--gap-sec", str(job.gap),
                                  "--crossfade-sec", str(job.crossfade), "--json")
            return await asyncio.to_thread(_render_result, action, job, video, chapters, rendered, len(tracks))
        except (_CliError, OSError, ValueError, RuntimeError) as exc:
            label = {"input": "입력 확인", "history": "플레이리스트 기록 조회"}.get(stage) or _STEPS[stage][0]
            result = {"status": "error", "stage": stage, "message": f"**{label} 실패**\n\n{exc}"}
            if isinstance(exc, _CliError) and exc.detail:
                result["message"] += f"\n\n{_isolated(exc.detail)}"
            if job is not None:
                result["output_dir"] = str(job.directory)
            return result


def _path(value, label):
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError(f"{label} 경로를 입력해 주세요.")
    path = Path(value).expanduser()
    if path.drive.startswith("\\\\"):
        raise ValueError(f"{label}은 로컬 경로를 사용해 주세요.")
    absolute = Path(os.path.abspath(path))
    _check_path(absolute, label)
    resolved = absolute.resolve()
    _check_path(resolved, label)
    return resolved


def _check_path(path, label):
    if (path.drive.startswith("\\\\") or path.is_relative_to(_PROTECTED_DATA)
            or path.name.lower() == ".env" or path.name.lower().startswith(".env.")):
        raise ValueError(f"{label}에 사용할 수 없는 경로입니다.")


def _existing_file(path, label, extensions=None):
    path = _path(path, label)
    if extensions is not None and path.suffix.lower() not in extensions:
        raise ValueError(f"{label} 파일 형식을 확인해 주세요: {path.name}")
    if not path.is_file():
        raise ValueError(f"{label} 파일을 찾을 수 없습니다: {path}")
    return path


def _urls(value):
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or not values:
        raise ValueError("YouTube 영상 또는 재생목록 URL을 하나 이상 입력해 주세요.")
    urls = []
    for index, url in enumerate(values, 1):
        if not isinstance(url, str) or not url.strip():
            raise ValueError(f"{index}번째 YouTube URL을 확인해 주세요.")
        url = url.strip()
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            port = parts.port
            valid = (parts.scheme in ("http", "https") and parts.username is None and (port is None or port > 0)
                     and "\\" not in url
                     and not any(char.isspace() or ord(char) < 32 for char in url)
                     and _YOUTUBE_HOST.fullmatch(host))
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"{index}번째 URL에는 youtube.com 또는 youtu.be의 HTTP(S) 주소를 입력해 주세요.")
        urls.append(url)
    return urls


def _seconds(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}은 0 이상의 초 단위 숫자여야 합니다.")
    try:
        seconds = float(value)
    except OverflowError:
        raise ValueError(f"{label} 값이 너무 큽니다.") from None
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"{label}은 0 이상의 유한한 숫자여야 합니다.")
    return seconds


def _load_tracks(manifest, required_parent=None):
    manifest = _existing_file(manifest, "트랙 목록", {".json"})
    if required_parent is not None and not manifest.is_relative_to(required_parent):
        raise ValueError("트랙 목록이 현재 다운로드 폴더 밖에 있습니다.")
    try:
        tracks = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("트랙 목록을 UTF-8 JSON으로 읽을 수 없습니다.") from exc
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("트랙 목록에 음원 객체 배열이 필요합니다.")
    normalized = []
    for index, track in enumerate(tracks, 1):
        if not isinstance(track, dict) or not isinstance(track.get("path"), str) or not track["path"].strip():
            raise ValueError(f"트랙 목록의 {index}번째 음원 경로를 확인해 주세요.")
        audio = _existing_file(manifest.parent / track["path"], f"{index}번째 음원", _AUDIO)
        if required_parent is not None and not audio.is_relative_to(required_parent):
            raise ValueError(f"{index}번째 음원이 현재 다운로드 폴더 밖에 있습니다.")
        title = track.get("title")
        normalized.append({"path": str(audio), "title": title if isinstance(title, str) and title.strip() else audio.stem})
    return normalized


def _render_tracks(args):
    audio_dir, manifest = args.get("audio_dir"), args.get("tracks_json")
    if bool(audio_dir) == bool(manifest):
        raise ValueError("음원 폴더(audio_dir)와 트랙 목록(tracks_json) 중 하나를 입력해 주세요.")
    if manifest:
        return _load_tracks(manifest)
    directory = _path(audio_dir, "음원 폴더")
    if not directory.is_dir():
        raise ValueError(f"음원 폴더를 찾을 수 없습니다: {directory}")
    manifest = directory / "tracks.json"
    if manifest.is_file():
        return _load_tracks(manifest)
    files = sorted((p for p in directory.iterdir() if p.suffix.lower() in _AUDIO and p.is_file()),
                   key=lambda p: (p.name.casefold(), p.name))
    if not files:
        raise ValueError(f"음원 폴더에 지원되는 파일이 없습니다: {directory}")
    return [{"path": str(_existing_file(p, "음원", _AUDIO)), "title": p.stem} for p in files]


def _job_dir(root, title):
    slug = re.sub(r"[\W_]+", "_", unicodedata.normalize("NFKC", title)).strip("_")[:56] or "playlist"
    prefix = f"{datetime.now(_KST):%Y%m%d_%H%M%S}_{slug}"
    root.mkdir(parents=True, exist_ok=True)
    for index in count(1):
        folder = root / (prefix if index == 1 else f"{prefix}_{index}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue


def _prepare(action, args):
    if action not in _BUILD_ACTIONS:
        raise ValueError("build_playlist, thumbnail_only, render_only, list_history 중 하나를 선택해 주세요.")
    urls = _urls(args.get("urls")) if action == "build_playlist" else []
    image = _existing_file(args.get("image_path"), "커버 이미지", _IMAGES)
    title, subtitle = args.get("title"), args.get("subtitle", "")
    if not isinstance(title, str) or not title.strip() or not isinstance(subtitle, str) or "\x00" in title + subtitle:
        raise ValueError("제목과 선택 부제목은 올바른 텍스트로 입력해 주세요.")
    title = title.strip()
    tracks = _render_tracks(args) if action == "render_only" else []
    gap = _seconds(args.get("gap_sec", 1.5), "트랙 간격") if action != "thumbnail_only" else 0
    crossfade = _seconds(args.get("crossfade_sec", 0), "크로스페이드") if action != "thumbnail_only" else 0

    tools = _path(os.getenv("PIRU_MEDIA_TOOLS_DIR") or r"C:\Project", "미디어 도구 폴더")
    root = _path(os.getenv("PIRU_MEDIA_OUTPUT_DIR") or r"C:\Project\media-output", "미디어 출력 폴더")
    executable = os.getenv("PIRU_MEDIA_PYTHON") or sys.executable
    python = _existing_file(shutil.which(executable) or executable, "미디어 Python", {".exe"} if os.name == "nt" else None)
    needed = {"build_playlist": tuple(_STEPS), "thumbnail_only": ("thumbnail",), "render_only": ("render",)}[action]
    scripts = {}
    for step in needed:
        label, folder, _ = _STEPS[step]
        scripts[step] = _existing_file(tools / folder / "cli.py", f"{label} CLI")
        if not scripts[step].is_relative_to(tools):
            raise ValueError(f"{label} CLI가 설정된 도구 폴더 밖에 있습니다.")

    if action == "thumbnail_only" and args.get("out_path") is not None:
        thumbnail = _path(args["out_path"], "썸네일 출력")
        if thumbnail == image or thumbnail.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
            raise ValueError("썸네일 출력은 원본과 다른 PNG, JPEG, WebP 또는 BMP 경로를 사용해 주세요.")
        directory = thumbnail.parent
    else:
        directory = _job_dir(root, title)
        thumbnail = directory / "thumbnail.png"
    return _Job(directory, python, scripts, image, title, subtitle, thumbnail, gap, crossfade, urls, tracks)


def _cli_result(output):
    for line in reversed(output.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "result":
            return event
    return None


async def _run(job, stage, *args):
    script = job.scripts[stage]
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    process = await asyncio.create_subprocess_exec(
        str(job.python), "-B", "-X", "utf8", str(script), *args, shell=False, cwd=script.parent,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **options,
    )
    collecting = asyncio.create_task(process.communicate())
    try:
        stdout, stderr = await asyncio.wait_for(asyncio.shield(collecting), timeout=_STEPS[stage][2])
    except (TimeoutError, asyncio.CancelledError) as exc:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(collecting, timeout=5)
        except TimeoutError:
            pass
        if isinstance(exc, TimeoutError):
            raise _CliError("설정된 실행 시간이 초과되었습니다.") from None
        raise
    return await asyncio.to_thread(_parse_output, stdout, stderr, process.returncode)


def _parse_output(stdout, stderr, returncode):
    output = stdout.decode("utf-8", "replace")
    errors = stderr.decode("utf-8", "replace")
    result = _cli_result(output)
    if returncode != 0 or not result or result.get("status") != "success":
        error_event = result or _cli_result(errors) or {}
        detail = error_event.get("message") or errors.strip()[-1200:] or output.strip()[-1200:]
        reason = (f"CLI가 종료 코드 {returncode}로 실패했습니다." if returncode
                  else "CLI에서 성공 결과 JSON을 받지 못했습니다.")
        raise _CliError(reason, str(detail)[:1200])
    return result


def _isolated(text, source="media_cli"):
    # Escape any attempt to close the data boundary, while preserving ordinary song title punctuation.
    text = "".join(char for char in text if char in "\n\t" or not unicodedata.category(char).startswith("C"))
    text = re.sub(r"</?untrusted_external_data\b(?:[ \t][^<>\r\n]*)?>?", lambda m: escape(m[0]),
                  text, flags=re.IGNORECASE)
    fence = "`" * max(3, max((len(m[0]) + 1 for m in re.finditer(r"`+", text)), default=3))
    return f'<untrusted_external_data source="{source}">\n{fence}text\n{text}\n{fence}\n</untrusted_external_data>'


def _history_line(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def _history_tracks(record):
    tracks = record.get("tracks")
    return [track for track in tracks if isinstance(track, dict)] if isinstance(tracks, list) else []


def _history_match(record, query):
    fields = [record.get("title"), record.get("subtitle")]
    for track in _history_tracks(record):
        fields.extend((track.get("title"), track.get("url")))
    return any(query in unicodedata.normalize("NFKC", _history_line(field)).casefold() for field in fields)


def _list_history(limit, query):
    if (isinstance(limit, bool) or not isinstance(limit, (int, float)) or not 1 <= limit <= 50 or limit % 1
            or not isinstance(query, str)):
        raise ValueError("조회 개수는 1~50의 정수, 검색어는 텍스트를 입력해 주세요.")
    root = _path(os.getenv("PIRU_MEDIA_OUTPUT_DIR") or r"C:\Project\media-output", "미디어 출력 폴더")
    path = _path(root / "playlist_history.json", "플레이리스트 기록")
    if not path.is_relative_to(root):
        raise ValueError("플레이리스트 기록이 미디어 출력 폴더 밖에 있습니다.")
    try:
        history = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        history = []
    except (UnicodeError, ValueError) as exc:
        raise ValueError("플레이리스트 기록 JSON을 읽을 수 없습니다.") from exc
    if not isinstance(history, list) or any(not isinstance(record, dict) for record in history):
        raise ValueError("플레이리스트 기록의 레코드 형식이 올바르지 않습니다.")

    query = unicodedata.normalize("NFKC", _history_line(query)).casefold()
    matched = [record for record in reversed(history) if not query or _history_match(record, query)]
    shown = matched[:int(limit)]
    lines = []
    for record in shown:
        title = _history_line(record.get("title")) or "제목 없음"
        subtitle = _history_line(record.get("subtitle"))
        created = _history_line(record.get("created_at"))
        tracks = _history_tracks(record)
        duration = record.get("duration_sec")
        try:
            duration = f" · {_seconds(duration, '재생 시간'):g}초"
        except ValueError:
            duration = ""
        title = f"{title} — {subtitle}" if subtitle else title
        lines.append(f"- {title} · {created or '날짜 없음'} · {len(tracks)}곡{duration}")
        for track in tracks:
            song = _history_line(track.get("title")) or "곡명 없음"
            url = _history_line(track.get("url"))
            lines.append(f"  - {song} ({url})" if url else f"  - {song}")
        for key, label in (("mp4_path", "MP4"), ("thumbnail_path", "썸네일"), ("chapters_path", "챕터")):
            artifact = _history_line(record.get(key))
            if artifact:
                lines.append(f"  - {label} {artifact}")
    detail = _isolated("\n".join(lines), "playlist_history") if lines else "조회할 플레이리스트 기록이 없습니다."
    return {"status": "success", "action": "list_history", "history_count": len(history),
            "matched_count": len(matched), "shown_count": len(shown),
            "message": f"## 플레이리스트 제작 이력\n\n전체 {len(history)}건 · 조회 결과 {len(matched)}건 · 표시 {len(shown)}건\n\n{detail}"}


def _render_result(action, job, video, chapters, rendered, track_count):
    _existing_file(video, "생성된 MP4")
    _existing_file(chapters, "생성된 챕터")
    duration = _seconds(rendered.get("duration_sec"), "렌더링 결과 재생 시간")
    chapter_text = chapters.read_text(encoding="utf-8-sig").rstrip("\n")
    if duration <= 0 or not chapter_text.startswith("00:00 ") or len(chapter_text.splitlines()) != track_count:
        raise ValueError("영상 재생 시간 또는 생성된 챕터 수를 확인해 주세요.")

    minutes, seconds = divmod(int(duration), 60)
    hours, minutes = divmod(minutes, 60)
    runtime = f"{hours}시간 {minutes}분 {seconds}초" if hours else f"{minutes}분 {seconds}초"
    lines = ["## 플레이리스트 영상 생성 완료", "", f"- MP4 `{video}`"]
    result = {"status": "success", "action": action, "output_dir": str(job.directory), "video_path": str(video),
              "chapters_path": str(chapters), "duration_sec": duration, "track_count": track_count}
    if action == "build_playlist":
        result["thumbnail_path"] = str(job.thumbnail)
        lines.append(f"- 썸네일 `{job.thumbnail}`")
    lines += [f"- 재생 시간 {runtime} · {track_count}트랙", f"- 챕터 파일 `{chapters}`", "",
              "### 유튜브 설명란용 챕터", "", _isolated(chapter_text)]
    result["message"] = "\n".join(lines)
    return result
