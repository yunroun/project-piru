"""
tools/plugins/github_tool.py
[Track 1] Git / GitHub 개발 비서 도구
- 로컬 Git 상태 조회(status), 변경사항 분석(diff), 최근 커밋 이력(log),
  민감정보 사전 검사 후 커밋 및 푸시(commit_and_push)를 지원합니다.
- GitHub REST API(httpx)로 리포지토리 조회(list_repos), 이슈 조회/등록(list_issues, create_issue),
  GitHub Actions CI 상태 점검(check_ci)을 지원합니다.
- 안전 장치:
  1) commit_and_push / create_issue는 core/workflows/safe_action_guard.py의 2단계 확인 게이트를 거칩니다.
  2) 커밋 전 .env, 인증 토큰, 개인정보 파일이 스테이징 대상에 포함되면 즉시 차단합니다.
"""

import asyncio
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
GITHUB_API_BASE = "https://api.github.com"
HTTP_TIMEOUT = 15.0

SENSITIVE_PATTERNS = (
    ".env",
    "credentials.json",
    "token.json",
    "email_accounts.json",
    "my_saju.txt",
    "my_2027_fortune.txt",
    "master_profile.json",
    "voiceprint.npy",
    ".pem",
    ".key",
)


def parse_github_owner_repo(remote_url: str) -> Optional[str]:
    """git remote URL에서 'owner/repo' 형식을 추출합니다."""
    url = (remote_url or "").strip()
    if not url:
        return None
    m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$", url)
    if m:
        return m.group(1)
    return None


def detect_sensitive_paths(porcelain_lines: List[str]) -> List[str]:
    """git status --porcelain 출력에서 민감 파일이 포함되었는지 탐지합니다."""
    flagged: List[str] = []
    for line in porcelain_lines:
        if len(line) < 4:
            continue
        path_part = line[3:].strip().strip('"').replace("\\", "/")
        low = path_part.lower()
        base = os.path.basename(low)
        if base == ".env.example" or base.endswith(".example.json"):
            continue
        if any(base == pat or low.endswith(pat) for pat in SENSITIVE_PATTERNS):
            flagged.append(path_part)
    return flagged


def _run_git_sync(args: List[str], cwd: Path, timeout: int = 20) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", "시스템에 git이 설치되어 있지 않습니다."
    except subprocess.TimeoutExpired:
        return 124, "", "git 명령 실행 시간이 초과되었습니다."
    except Exception as e:
        return 1, "", str(e)


class GitHubAssistantTool(BaseTool):
    @property
    def name(self) -> str:
        return "github_assistant"

    @property
    def description(self) -> str:
        return (
            "로컬 Git 및 GitHub 개발 비서 도구. "
            "변경 파일 확인(status), 변경 코드 diff 분석(diff), 최근 커밋 이력(log), "
            "민감정보 검사 후 커밋 및 GitHub 푸시(commit_and_push), "
            "GitHub 리포지토리 목록(list_repos), 이슈 조회/등록(list_issues, create_issue), "
            "GitHub Actions CI 상태 확인(check_ci)을 수행합니다. "
            "commit_and_push와 create_issue는 2단계 안전 확인 게이트를 자동으로 거칩니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "status",
                        "diff",
                        "log",
                        "commit_and_push",
                        "list_repos",
                        "list_issues",
                        "create_issue",
                        "check_ci",
                    ],
                    "description": "수행할 Git/GitHub 작업",
                },
                "repo_path": {
                    "type": "string",
                    "description": "로컬 Git 프로젝트 폴더 경로 (미지정 시 현재 피루 프로젝트 폴더 사용)",
                },
                "repo": {
                    "type": "string",
                    "description": "GitHub 원격 저장소 'owner/repo' 형식 (미지정 시 로컬 origin에서 자동 추출)",
                },
                "message": {
                    "type": "string",
                    "description": "action='commit_and_push'일 때 사용할 커밋 메시지 (예: 'feat: add notion integration')",
                },
                "title": {
                    "type": "string",
                    "description": "action='create_issue'일 때 이슈 제목",
                },
                "body": {
                    "type": "string",
                    "description": "action='create_issue'일 때 이슈 본문",
                },
                "limit": {
                    "type": "integer",
                    "description": "log / list_repos / list_issues / check_ci 조회 개수 (기본 8)",
                },
            },
            "required": ["action"],
        }

    def _resolve_repo_path(self, raw_path: str) -> Path:
        p = (raw_path or os.getenv("GITHUB_DEFAULT_REPO_PATH", "")).strip()
        if not p:
            return PROJECT_ROOT
        return Path(p).resolve()

    def _github_headers(self) -> Dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = os.getenv("GITHUB_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _detect_owner_repo(self, repo_arg: str, repo_path: Path) -> Optional[str]:
        if repo_arg and "/" in repo_arg:
            return repo_arg.strip()
        rc, out, _ = await asyncio.to_thread(_run_git_sync, ["remote", "get-url", "origin"], repo_path)
        if rc == 0 and out:
            return parse_github_owner_repo(out)
        return None

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "status").strip().lower()
        repo_path = self._resolve_repo_path(str(kwargs.get("repo_path") or ""))
        limit = max(1, min(int(kwargs.get("limit") or 8), 25))

        # --- 로컬 Git 작업 ---
        if action in ("status", "diff", "log", "commit_and_push"):
            if not repo_path.exists() or not (repo_path / ".git").exists():
                return {
                    "status": "error",
                    "message": f"'{repo_path}' 폴더가 유효한 Git 저장소가 아닙니다.",
                }

            if action == "status":
                rc_b, branch, _ = await asyncio.to_thread(_run_git_sync, ["branch", "--show-current"], repo_path)
                rc_s, porcelain, err_s = await asyncio.to_thread(_run_git_sync, ["status", "--porcelain"], repo_path)
                rc_r, remote, _ = await asyncio.to_thread(_run_git_sync, ["remote", "get-url", "origin"], repo_path)
                if rc_s != 0:
                    return {"status": "error", "message": f"git status 실패: {err_s}"}
                lines = [ln for ln in porcelain.splitlines() if ln.strip()]
                sensitive = detect_sensitive_paths(lines)
                return {
                    "status": "success",
                    "repo_path": str(repo_path),
                    "branch": branch if rc_b == 0 else "unknown",
                    "remote": remote if rc_r == 0 else "(원격 미설정)",
                    "changed_count": len(lines),
                    "changes": lines[:40],
                    "sensitive_warning": sensitive,
                }

            if action == "diff":
                rc_st, stat_out, _ = await asyncio.to_thread(_run_git_sync, ["diff", "--stat"], repo_path)
                rc_d, diff_out, err_d = await asyncio.to_thread(_run_git_sync, ["diff"], repo_path)
                _, untracked, _ = await asyncio.to_thread(
                    _run_git_sync, ["ls-files", "--others", "--exclude-standard"], repo_path
                )
                if rc_d != 0:
                    return {"status": "error", "message": f"git diff 실패: {err_d}"}
                preview = diff_out[:3500] + ("\n... (diff가 길어 일부 생략됨)" if len(diff_out) > 3500 else "")
                return {
                    "status": "success",
                    "repo_path": str(repo_path),
                    "diff_stat": stat_out or "(수정된 추적 파일 없음)",
                    "untracked_files": [f for f in untracked.splitlines() if f.strip()][:30],
                    "diff_preview": preview or "(변경 내용 없음)",
                }

            if action == "log":
                rc, out, err = await asyncio.to_thread(
                    _run_git_sync, ["log", f"-n{limit}", "--oneline", "--decorate"], repo_path
                )
                if rc != 0:
                    return {"status": "error", "message": f"git log 실패: {err}"}
                return {
                    "status": "success",
                    "repo_path": str(repo_path),
                    "commits": [ln for ln in out.splitlines() if ln.strip()],
                }

            if action == "commit_and_push":
                commit_msg = str(kwargs.get("message") or "").strip()
                if not commit_msg:
                    return {"status": "error", "message": "커밋 메시지(message)가 필요합니다."}

                rc_s, porcelain, err_s = await asyncio.to_thread(_run_git_sync, ["status", "--porcelain"], repo_path)
                if rc_s != 0:
                    return {"status": "error", "message": f"git status 확인 실패: {err_s}"}
                lines = [ln for ln in porcelain.splitlines() if ln.strip()]
                if not lines:
                    return {"status": "success", "message": "변경된 파일이 없어 커밋할 내용이 없습니다."}

                sensitive = detect_sensitive_paths(lines)
                if sensitive:
                    return {
                        "status": "blocked",
                        "message": f"민감 파일({', '.join(sensitive)})이 커밋 대상에 감지되어 보안을 위해 업로드를 차단했습니다. .gitignore를 확인해 주세요.",
                    }

                rc_a, _, err_a = await asyncio.to_thread(_run_git_sync, ["add", "-A"], repo_path)
                if rc_a != 0:
                    return {"status": "error", "message": f"git add 실패: {err_a}"}

                rc_c, out_c, err_c = await asyncio.to_thread(_run_git_sync, ["commit", "-m", commit_msg], repo_path)
                if rc_c != 0:
                    return {"status": "error", "message": f"git commit 실패: {err_c or out_c}"}

                rc_p, out_p, err_p = await asyncio.to_thread(_run_git_sync, ["push"], repo_path, 30)
                if rc_p != 0:
                    return {
                        "status": "partial_error",
                        "message": f"로컬 커밋은 완료되었으나 git push에 실패했습니다: {err_p or out_p}",
                        "commit_output": out_c,
                    }

                return {
                    "status": "success",
                    "message": f"'{repo_path.name}' 변경사항({len(lines)}개 항목)을 커밋('{commit_msg}')하고 GitHub에 성공적으로 푸시했습니다.",
                    "commit_output": out_c,
                    "push_output": out_p or err_p,
                }

        # --- GitHub 원격 REST API 작업 ---
        headers = self._github_headers()
        has_token = "Authorization" in headers

        try:
            async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
                if action == "list_repos":
                    if not has_token:
                        return {
                            "status": "not_configured",
                            "message": "리포지토리 목록 조회에는 `.env`의 `GITHUB_TOKEN` (GitHub Personal Access Token) 설정이 필요합니다.",
                        }
                    resp = await client.get(
                        f"{GITHUB_API_BASE}/user/repos",
                        headers=headers,
                        params={"sort": "updated", "per_page": limit},
                    )
                    if resp.status_code != 200:
                        return {"status": "error", "message": f"GitHub API 오류 ({resp.status_code}): {resp.text[:250]}"}
                    repos = [
                        {
                            "full_name": r.get("full_name"),
                            "private": r.get("private"),
                            "updated_at": r.get("updated_at"),
                            "url": r.get("html_url"),
                        }
                        for r in resp.json()
                    ]
                    return {"status": "success", "count": len(repos), "repos": repos}

                owner_repo = await self._detect_owner_repo(str(kwargs.get("repo") or ""), repo_path)
                if not owner_repo:
                    return {"status": "error", "message": "대상 GitHub 저장소(owner/repo)를 지정하거나 로컬 origin을 연결해 주세요."}

                if action == "list_issues":
                    resp = await client.get(
                        f"{GITHUB_API_BASE}/repos/{owner_repo}/issues",
                        headers=headers,
                        params={"state": "open", "per_page": limit},
                    )
                    if resp.status_code != 200:
                        return {"status": "error", "message": f"이슈 조회 실패 ({resp.status_code}): {resp.text[:250]}"}
                    issues = [
                        {
                            "number": i.get("number"),
                            "title": i.get("title"),
                            "is_pr": "pull_request" in i,
                            "updated_at": i.get("updated_at"),
                            "url": i.get("html_url"),
                        }
                        for i in resp.json()
                    ]
                    return {"status": "success", "repo": owner_repo, "count": len(issues), "issues": issues}

                if action == "create_issue":
                    if not has_token:
                        return {
                            "status": "not_configured",
                            "message": "GitHub 이슈 등록에는 `.env`의 `GITHUB_TOKEN` 설정이 필요합니다.",
                        }
                    title = str(kwargs.get("title") or "").strip()
                    body = str(kwargs.get("body") or "").strip()
                    if not title:
                        return {"status": "error", "message": "이슈 제목(title)을 입력해 주세요."}
                    resp = await client.post(
                        f"{GITHUB_API_BASE}/repos/{owner_repo}/issues",
                        headers=headers,
                        json={"title": title, "body": body},
                    )
                    if resp.status_code not in (200, 201):
                        return {"status": "error", "message": f"이슈 등록 실패 ({resp.status_code}): {resp.text[:250]}"}
                    created = resp.json()
                    return {
                        "status": "success",
                        "number": created.get("number"),
                        "url": created.get("html_url"),
                        "message": f"'{owner_repo}' 저장소에 이슈 #{created.get('number')}('{title}')를 등록했습니다.",
                    }

                if action == "check_ci":
                    resp = await client.get(
                        f"{GITHUB_API_BASE}/repos/{owner_repo}/actions/runs",
                        headers=headers,
                        params={"per_page": limit},
                    )
                    if resp.status_code != 200:
                        return {"status": "error", "message": f"CI 상태 조회 실패 ({resp.status_code}): {resp.text[:250]}"}
                    runs = [
                        {
                            "name": r.get("name"),
                            "status": r.get("status"),
                            "conclusion": r.get("conclusion"),
                            "created_at": r.get("created_at"),
                            "url": r.get("html_url"),
                        }
                        for r in resp.json().get("workflow_runs", [])
                    ]
                    return {"status": "success", "repo": owner_repo, "runs": runs}

                return {"status": "error", "message": f"지원하지 않는 Git/GitHub 작업입니다: {action}"}
        except Exception as e:
            return {"status": "error", "message": f"GitHub API 연동 오류: {e}"}
