"""
tools/registry.py
피루의 도구들을 관리하고 실행하는 중앙 도구 레지스트리(Tool Registry) 모듈입니다.
- tools/plugins 폴더의 플러그인 추가 · 수정(mtime 변경) · 삭제를 서버 재시작 없이 실시간 핫 리로드합니다.
- 동적으로 추가된 MCP 어댑터나 외부 등록 도구는 보존하면서 로컬 플러그인만 안전하게 갱신합니다.
- 새 플러그인이 추가되면 SkillRouter에도 동적 스킬 팩을 자동 동기화해 즉시 대화에서 호출할 수 있게 합니다.
"""

import asyncio
import hashlib
import importlib
import importlib.util
import inspect
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from google.genai import types

from tools.base import BaseTool

# 로그에 평문으로 남기면 안 되는 인자
# - 승인 토큰(_piru_approval 등 _piru_ 접두 키): 어떤 도구든 값 전체를 가림
# - 스크립트 본문: script_runner 호출이거나 승인 토큰이 함께 온 호출이면 길이·해시 앞자리만 남김
REDACTED = "<redacted>"
SECRET_ARG_PREFIX = "_piru_"
REDACT_ARGS_BY_TOOL: Dict[str, Set[str]] = {"script_runner": {"script"}}


def redact_tool_args(tool_name: str, args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """도구 호출 인자를 로그용으로 마스킹한 사본을 반환합니다 (원본은 바꾸지 않음)."""
    if not isinstance(args, dict):
        return {}
    has_secret = any(str(k).startswith(SECRET_ARG_PREFIX) for k in args)
    body_keys = REDACT_ARGS_BY_TOOL.get(tool_name, set()) | ({"script"} if has_secret else set())
    masked: Dict[str, Any] = {}
    for key, value in args.items():
        if str(key).startswith(SECRET_ARG_PREFIX):
            masked[key] = REDACTED
        elif key in body_keys:
            if isinstance(value, str):
                digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12]
                masked[key] = f"{REDACTED} ({len(value)}자, sha256 {digest}…)"
            else:
                masked[key] = REDACTED
        else:
            masked[key] = value
    return masked


class ToolRegistry:
    def __init__(self, plugins_dir: Optional[Path] = None, auto_init: bool = True):
        self.tools: Dict[str, BaseTool] = {}
        self._file_mtimes: Dict[str, float] = {}
        self._module_tools: Dict[str, List[str]] = {}
        self._load_errors: Dict[str, str] = {}
        self._dynamic_skill_names: Set[str] = set()
        self._last_scan_at: float = 0.0
        self._watcher_task: Optional[asyncio.Task] = None
        self.plugins_dir = Path(plugins_dir) if plugins_dir else (Path(__file__).resolve().parent / "plugins")
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        if auto_init:
            self.auto_discover()

    def register(self, tool: BaseTool):
        """새로운 도구를 레지스트리에 수동 등록합니다."""
        self.tools[tool.name] = tool
        print(f"[ToolRegistry] 새로운 도구 장착 완료: '{tool.name}'")

    def unregister(self, tool_name: str) -> bool:
        """등록된 도구를 레지스트리에서 제거합니다."""
        if tool_name in self.tools:
            del self.tools[tool_name]
            self._remove_dynamic_skill(tool_name)
            return True
        return False

    def _sync_dynamic_skill(self, tool: BaseTool, module: Any) -> None:
        """
        새 로컬 플러그인이 core/skill_router.py에 정적 등록되어 있지 않더라도
        즉시 대화에서 라우팅될 수 있도록 동적 SkillPack을 동기화합니다.
        """
        try:
            from core.skill_router import CORE_TOOLS, SkillPack, skill_router
        except Exception:
            return

        t_name = tool.name
        if t_name in CORE_TOOLS:
            return

        pack_name = f"dynamic_plugin_{t_name}"
        # 이미 정적 스킬 팩에 등록된 도구면 중복 등록하지 않음
        for existing in skill_router.packs:
            if existing.name != pack_name and t_name in existing.tools:
                return

        raw_keywords = getattr(tool, "SKILL_KEYWORDS", None) or getattr(module, "SKILL_KEYWORDS", None) or []
        keywords: List[str] = []
        for kw in raw_keywords:
            s = str(kw).strip().lower()
            if s and s not in keywords:
                keywords.append(s)
        # 기본 트리거 키워드(도구 이름·공백 치환) 보장
        for fallback_kw in (t_name.lower(), t_name.replace("_", " ").lower()):
            if fallback_kw and fallback_kw not in keywords:
                keywords.append(fallback_kw)

        instructions = (
            getattr(tool, "SKILL_INSTRUCTIONS", None)
            or getattr(module, "SKILL_INSTRUCTIONS", None)
            or (
                f"[장착 동적 플러그인: {t_name}]\n"
                f"- {tool.description}\n"
                f"- 관련 요청이 들어오면 반드시 `{t_name}` 도구를 호출하여 처리하십시오."
            )
        )

        # 기존 동적 팩 교체
        skill_router.packs = [p for p in skill_router.packs if p.name != pack_name]
        skill_router.packs.append(
            SkillPack(
                name=pack_name,
                description=f"동적 핫 리로드 플러그인 ({t_name})",
                tools=[t_name],
                keywords=keywords,
                instructions=str(instructions),
            )
        )
        self._dynamic_skill_names.add(pack_name)

    def _remove_dynamic_skill(self, tool_name: str) -> None:
        pack_name = f"dynamic_plugin_{tool_name}"
        if pack_name not in self._dynamic_skill_names:
            return
        try:
            from core.skill_router import skill_router
            skill_router.packs = [p for p in skill_router.packs if p.name != pack_name]
        except Exception:
            pass
        self._dynamic_skill_names.discard(pack_name)

    def _module_name_for_file(self, file: Path) -> str:
        default_dir = Path(__file__).resolve().parent / "plugins"
        if self.plugins_dir.resolve() == default_dir.resolve():
            return f"tools.plugins.{file.stem}"
        # 격리 테스트 등 외부 플러그인 디렉터리용 고유 모듈명
        return f"_piru_ext_plugin_{abs(hash(str(self.plugins_dir.resolve())))}_{file.stem}"

    def _load_module_from_file(self, file: Path, module_name: str) -> Any:
        default_dir = Path(__file__).resolve().parent / "plugins"
        importlib.invalidate_caches()
        if self.plugins_dir.resolve() == default_dir.resolve():
            if module_name in sys.modules:
                return importlib.reload(sys.modules[module_name])
            return importlib.import_module(module_name)

        spec = importlib.util.spec_from_file_location(module_name, str(file))
        if spec is None or spec.loader is None:
            raise ImportError(f"모듈 스펙을 생성할 수 없습니다: {file}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module

    def auto_discover(self, force: bool = False) -> Dict[str, Any]:
        """tools/plugins 디렉터리에서 추가 · 수정 · 삭제된 플러그인을 스마트 핫 리로드합니다."""
        summary: Dict[str, Any] = {
            "added": [],
            "reloaded": [],
            "removed": [],
            "errors": {},
            "total_tools": len(self.tools),
        }
        if not self.plugins_dir.exists():
            return summary

        current_files: Dict[str, Path] = {}
        for file in sorted(self.plugins_dir.glob("*.py")):
            if file.name.startswith("__"):
                continue
            current_files[self._module_name_for_file(file)] = file

        # 1. 삭제된 플러그인 파일 정리 (MCP 등 외부 등록 도구는 절대 건드리지 않음)
        known_modules = set(self._file_mtimes.keys()) | set(self._module_tools.keys())
        for removed_mod in sorted(known_modules - set(current_files.keys())):
            old_tools = self._module_tools.pop(removed_mod, [])
            for t_name in old_tools:
                if self.unregister(t_name):
                    summary["removed"].append(t_name)
                    print(f"[ToolRegistry Hot-Reload] 플러그인 파일 삭제로 도구 해제: '{t_name}'")
            self._file_mtimes.pop(removed_mod, None)
            sys.modules.pop(removed_mod, None)

        # 2. 추가 또는 수정된 플러그인 파일 로드/리로드
        for module_name, file in current_files.items():
            try:
                mtime = file.stat().st_mtime
            except OSError:
                continue

            is_known = module_name in self._file_mtimes
            if not force and is_known and self._file_mtimes.get(module_name) == mtime and module_name in sys.modules:
                continue

            try:
                module = self._load_module_from_file(file, module_name)
                self._file_mtimes[module_name] = mtime
                self._load_errors.pop(file.name, None)

                # 기존 이 모듈이 등록했던 도구 중 사라진 도구 정리
                prev_tools = set(self._module_tools.get(module_name, []))
                discovered_tools: List[str] = []

                for attr_name in dir(module):
                    attr = getattr(module, attr_name)
                    if (
                        inspect.isclass(attr)
                        and issubclass(attr, BaseTool)
                        and attr is not BaseTool
                        and not inspect.isabstract(attr)
                    ):
                        tool_instance = attr()
                        self.register(tool_instance)
                        self._sync_dynamic_skill(tool_instance, module)
                        discovered_tools.append(tool_instance.name)

                for stale_tool in prev_tools - set(discovered_tools):
                    self.unregister(stale_tool)
                    summary["removed"].append(stale_tool)

                self._module_tools[module_name] = discovered_tools
                for t_name in discovered_tools:
                    if is_known:
                        summary["reloaded"].append(t_name)
                    else:
                        summary["added"].append(t_name)
            except Exception as e:
                err_text = f"{type(e).__name__}: {e}"
                self._load_errors[file.name] = err_text
                summary["errors"][file.name] = err_text
                print(f"[ToolRegistry Error] 플러그인 로드 실패 ({file.name}): {err_text}")

        self._last_scan_at = time.time()
        summary["total_tools"] = len(self.tools)
        summary["errors"] = dict(self._load_errors)
        return summary

    def reload_plugins(self, force: bool = True) -> Dict[str, Any]:
        """서버 재시작 없이 모든 로컬 플러그인을 즉시 핫 리로드하고 변경 결과를 반환합니다."""
        return self.auto_discover(force=force)

    def get_plugin_status(self) -> Dict[str, Any]:
        """현재 장착된 로컬 플러그인, 동적/MCP 도구, 로드 오류 현황을 반환합니다."""
        self.auto_discover(force=False)
        local_tool_names: Set[str] = set()
        local_plugins: List[Dict[str, Any]] = []
        for mod_name, t_names in sorted(self._module_tools.items()):
            local_tool_names.update(t_names)
            file_stem = mod_name.rsplit(".", 1)[-1]
            local_plugins.append({
                "module": mod_name,
                "file": f"{file_stem}.py",
                "tools": list(t_names),
                "mtime": self._file_mtimes.get(mod_name, 0.0),
            })

        dynamic_tools = sorted(t for t in self.tools.keys() if t not in local_tool_names)
        return {
            "plugins_dir": str(self.plugins_dir),
            "total_tools": len(self.tools),
            "local_plugin_files": len(local_plugins),
            "local_tool_count": len(local_tool_names),
            "dynamic_external_tools": dynamic_tools,
            "load_errors": dict(self._load_errors),
            "plugins": local_plugins,
        }

    def start_hot_reload_watcher(self, interval_sec: float = 3.0) -> None:
        """백그라운드에서 tools/plugins 디렉터리를 주기적으로 감시해 변경 즉시 핫 리로드합니다.
        (변경 감지는 이 감시자가 전담 — 도구 실행·목록 생성 때마다 다시 스캔하지 않음)"""
        if self._watcher_task and not self._watcher_task.done():
            return

        async def _watch_loop():
            while True:
                await asyncio.sleep(max(1.0, float(interval_sec)))
                try:
                    res = self.auto_discover(force=False)
                    if res["added"] or res["reloaded"] or res["removed"]:
                        print(
                            f"[ToolRegistry Watcher] 핫 리로드 반영 — "
                            f"추가:{res['added']} / 갱신:{res['reloaded']} / 제거:{res['removed']}"
                        )
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    print(f"[ToolRegistry Watcher Warning] {e}")

        try:
            loop = asyncio.get_running_loop()
            self._watcher_task = loop.create_task(_watch_loop())
        except RuntimeError:
            pass

    def _iter_selected_tools(self, allowed_names: Optional[List[str]] = None) -> List[BaseTool]:
        if allowed_names is None:
            return list(self.tools.values())
        allowed_set = set(allowed_names)
        return [tool for name, tool in self.tools.items() if name in allowed_set]

    def get_gemini_tools(self, allowed_names: Optional[List[str]] = None) -> List[types.Tool]:
        """Gemini LLM이 이해할 수 있는 Function Calling 규격으로 변환합니다."""
        selected = self._iter_selected_tools(allowed_names)
        if not selected:
            return []

        func_declarations = []
        for tool in selected:
            func_declarations.append(
                types.FunctionDeclaration(
                    name=tool.name,
                    description=tool.description,
                    parameters=tool.parameters_schema
                )
            )

        return [types.Tool(function_declarations=func_declarations)]

    def get_openai_tools(self, allowed_names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """OpenAI 호환 API(Groq, OpenAI, Ollama /v1/chat/completions)용 Function Calling 규격으로 변환합니다."""
        selected = self._iter_selected_tools(allowed_names)
        if not selected:
            return []

        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters_schema,
                },
            }
            for tool in selected
        ]

    async def execute_tool(self, tool_name: str, args: Dict[str, Any], *, quiet: bool = False) -> Any:
        """이름에 해당하는 도구를 찾아 실행합니다.
        quiet=True: 위젯 새로고침·백그라운드 작업처럼 사용자가 요청하지 않은 실행 → 아바타 상태를 바꾸지 않음"""
        if tool_name not in self.tools:
            return f"오류: '{tool_name}' 도구를 찾을 수 없습니다."

        tool = self.tools[tool_name]
        # [5-7] 반응형 아바타: 도구 실행 중 상태 (실패해도 도구 실행에는 영향 없음)
        token = None
        presence = None
        if not quiet:
            try:
                from core.presence import presence, tool_label
                token = presence.begin("tool", tool_label(tool_name), source=tool_name)
            except Exception:
                presence = None
        ok = False
        result = {"status": "error"}
        try:
            print(f"\n[Tool Execution] 피루가 도구를 실행합니다: '{tool_name}' (인자: {redact_tool_args(tool_name, args)})")
            result = await tool.execute(**args)
            ok = not (isinstance(result, dict) and str(result.get("status", "")).lower() in ("error", "failed", "fail"))
            return result
        except Exception as e:
            result = f"도구 실행 중 오류가 발생했습니다: {str(e)}"
            return result
        finally:
            if not quiet:
                from core.workflows.repair_feedback import observe_result
                observe_result(tool_name, args, result)
            if presence is not None:
                try:
                    presence.end(token, ok=ok)
                except Exception:
                    pass


# 싱글톤 인스턴스
registry = ToolRegistry()
