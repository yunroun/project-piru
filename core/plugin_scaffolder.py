"""
core/plugin_scaffolder.py
피루(Piru) 도구 플러그인 자동 스캐폴더(Scaffolder) 모듈입니다.
- *"새 도구 뼈대 만들어줘"* 요청으로 `tools/plugins/<tool_name>_tool.py` 표준 `BaseTool` 템플릿을 생성합니다.
- 생성 직전 파이썬 구문 검증(`compile`)을 수행하고, 저장 직후 `ToolRegistry` 핫 리로드로 즉시 장착합니다.
"""

from __future__ import annotations

import json
import keyword
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

KST = timezone(timedelta(hours=9))
DEFAULT_PLUGINS_DIR = Path(__file__).resolve().parent.parent / "tools" / "plugins"
SCAFFOLD_MARKER = "# @piru-scaffolded"


def sanitize_tool_name(raw_name: str) -> str:
    """사용자 입력을 안전한 영문 snake_case 도구 식별자로 정규화합니다."""
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", (raw_name or "").strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        raise ValueError("도구 이름(영문 snake_case, 예: 'exchange_rate', 'book_tracker')을 지정해 주세요.")
    if not cleaned[0].isalpha():
        cleaned = f"custom_{cleaned}"
    cleaned = cleaned[:48].rstrip("_")
    if keyword.iskeyword(cleaned) or cleaned in ("init", "base", "registry", "plugin_manager"):
        raise ValueError(f"'{cleaned}'은(는) 예약어이므로 다른 도구 이름을 사용해 주세요.")
    return cleaned


def _to_pascal_case(snake: str) -> str:
    parts = [p for p in snake.split("_") if p]
    base = "".join(p.capitalize() for p in parts) or "Custom"
    return base if base.endswith("Tool") else f"{base}Tool"


def render_plugin_template(
    tool_name: str,
    description: str,
    *,
    keywords: Optional[List[str]] = None,
    actions: Optional[List[str]] = None,
    extra_params: Optional[List[Dict[str, str]]] = None,
) -> str:
    """표준 BaseTool 규격 + 동적 SkillRouter 키워드가 포함된 플러그인 소스를 생성합니다."""
    safe_name = sanitize_tool_name(tool_name)
    class_name = _to_pascal_case(safe_name)
    desc_clean = (description or f"{safe_name} 사용자 정의 피루 플러그인 도구").strip()
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")

    kw_list: List[str] = []
    for k in (keywords or []):
        s = str(k).strip()
        if s and s not in kw_list:
            kw_list.append(s)
    if safe_name not in kw_list:
        kw_list.append(safe_name)

    act_list: List[str] = []
    for a in (actions or ["run", "status"]):
        s = re.sub(r"[^a-zA-Z0-9_]+", "_", str(a).strip().lower()).strip("_")
        if s and s not in act_list:
            act_list.append(s)
    if not act_list:
        act_list = ["run", "status"]

    # JSON Schema properties 구성
    props: Dict[str, Dict[str, Any]] = {
        "action": {
            "type": "string",
            "enum": act_list,
            "description": f"실행할 작업 ({', '.join(act_list)})",
        },
        "query": {
            "type": "string",
            "description": "작업에 전달할 입력값 또는 검색어 (선택)",
        },
    }
    param_sig_parts = [f'action: str = "{act_list[0]}"', 'query: str = ""']
    for ep in (extra_params or []):
        p_name = re.sub(r"[^a-zA-Z0-9_]+", "_", str(ep.get("name", "")).strip().lower()).strip("_")
        if not p_name or p_name in props or keyword.iskeyword(p_name):
            continue
        p_type = str(ep.get("type", "string")).strip().lower()
        if p_type not in ("string", "integer", "number", "boolean"):
            p_type = "string"
        p_desc = str(ep.get("description", f"{p_name} 파라미터")).strip()
        props[p_name] = {"type": p_type, "description": p_desc}
        py_type = {"string": "str", "integer": "int", "number": "float", "boolean": "bool"}[p_type]
        py_default = {"string": '""', "integer": "0", "number": "0.0", "boolean": "False"}[p_type]
        param_sig_parts.append(f"{p_name}: {py_type} = {py_default}")

    schema_dict = {
        "type": "object",
        "properties": props,
        "required": ["action"],
    }
    schema_json = json.dumps(schema_dict, ensure_ascii=False, indent=12)
    # indent alignment inside @property
    schema_lines = schema_json.splitlines()
    formatted_schema = schema_lines[0] + "\n" + "\n".join(schema_lines[1:-1]) + "\n        }"

    kw_literal = json.dumps(kw_list, ensure_ascii=False)
    sig_str = ", ".join(param_sig_parts)

    # action 분기 블록 생성
    branch_lines: List[str] = []
    for idx, act in enumerate(act_list):
        head = "if" if idx == 0 else "elif"
        branch_lines.append(f'        {head} action == "{act}":')
        branch_lines.append("            # TODO: 이 위치에 실제 비즈니스 로직을 구현하세요.")
        branch_lines.append("            # (외부 웹/메일/API 본문을 반환할 때는 <untrusted_external_data> 태그로 격리하세요.)")
        branch_lines.append("            return {")
        branch_lines.append('                "status": "success",')
        branch_lines.append('                "tool": self.name,')
        branch_lines.append(f'                "action": "{act}",')
        branch_lines.append('                "query": query,')
        branch_lines.append(
            f'                "message": f"[{{self.name}}] \'{act}\' 뼈대 동작이 정상 실행되었습니다. (query={{query!r}})",'
        )
        branch_lines.append("            }")
    branch_lines.append("        return {")
    branch_lines.append('            "status": "error",')
    branch_lines.append('            "message": f"지원하지 않는 action입니다: {action}",')
    branch_lines.append("        }")
    branches_block = "\n".join(branch_lines)

    code = f'''"""
tools/plugins/{safe_name}_tool.py
{SCAFFOLD_MARKER}
생성 시각: {now_str}
설명: {desc_clean}

개발 참고 (AGENTS.md 규칙):
- `core.workflows.*` 모듈은 순환 참조 방지를 위해 최상단에서 import하지 말고 `execute()` 내부에서 지연 import 하세요.
- 파일을 저장하면 피루 서버를 재시작하지 않아도 ToolRegistry 핫 리로드가 즉시 반영합니다.
"""

from typing import Any, Dict

from tools.base import BaseTool


class {class_name}(BaseTool):
    # SkillRouter 동적 자동 라우팅용 키워드 (원하는 한국어/영어 트리거를 자유롭게 추가하세요)
    SKILL_KEYWORDS = {kw_literal}
    SKILL_INSTRUCTIONS = (
        "[장착 플러그인: {safe_name}]\\n"
        "- {desc_clean}\\n"
        "- 관련 요청 시 `{safe_name}` 도구를 호출하여 결과를 간결하게 보고하십시오."
    )

    @property
    def name(self) -> str:
        return "{safe_name}"

    @property
    def description(self) -> str:
        return {json.dumps(desc_clean, ensure_ascii=False)}

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {formatted_schema}

    async def execute(self, {sig_str}, **kwargs: Any) -> Dict[str, Any]:
{branches_block}
'''
    return code


def scaffold_plugin(
    tool_name: str,
    description: str = "",
    *,
    keywords: Optional[List[str]] = None,
    actions: Optional[List[str]] = None,
    extra_params: Optional[List[Dict[str, str]]] = None,
    overwrite: bool = False,
    plugins_dir: Optional[Path] = None,
    auto_reload: bool = True,
) -> Dict[str, Any]:
    """새 BaseTool 플러그인 파일을 생성하고 구문 검증 후 즉시 핫 리로드합니다."""
    safe_name = sanitize_tool_name(tool_name)
    target_dir = Path(plugins_dir) if plugins_dir else DEFAULT_PLUGINS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    file_name = f"{safe_name}_tool.py"
    target_path = (target_dir / file_name).resolve()
    if target_path.parent != target_dir.resolve():
        raise ValueError("잘못된 파일 경로입니다.")

    if target_path.exists():
        existing_text = target_path.read_text(encoding="utf-8", errors="ignore")
        if SCAFFOLD_MARKER not in existing_text:
            raise FileExistsError(
                f"기존 내장 플러그인 '{file_name}'은(는) 보호되어 덮어쓸 수 없습니다. 다른 이름을 사용해 주세요."
            )
        if not overwrite:
            raise FileExistsError(
                f"이미 '{file_name}' 파일이 존재합니다. 덮어쓰려면 overwrite=True를 지정하세요."
            )

    code = render_plugin_template(
        safe_name,
        description,
        keywords=keywords,
        actions=actions,
        extra_params=extra_params,
    )

    # 저장 전 구문 검증 (문법 오류 파일 생성 원천 차단)
    compile(code, str(target_path), "exec")
    target_path.write_text(code, encoding="utf-8")

    reload_info: Dict[str, Any] = {}
    if auto_reload and target_dir.resolve() == DEFAULT_PLUGINS_DIR.resolve():
        from tools.registry import registry
        reload_info = registry.auto_discover(force=False)

    return {
        "status": "success",
        "tool_name": safe_name,
        "class_name": _to_pascal_case(safe_name),
        "file_path": str(target_path),
        "file_name": file_name,
        "keywords": keywords or [safe_name],
        "actions": actions or ["run", "status"],
        "hot_reloaded": bool(reload_info),
        "reload_summary": reload_info,
        "message": (
            f"새 플러그인 뼈대 '{file_name}' (`{safe_name}`)을 생성하고 즉시 핫 리로드했습니다. "
            f"서버 재시작 없이 바로 테스트·수정할 수 있습니다."
        ),
    }


def remove_scaffolded_plugin(
    tool_name: str,
    *,
    plugins_dir: Optional[Path] = None,
    auto_reload: bool = True,
) -> Dict[str, Any]:
    """스캐폴더로 생성된(`# @piru-scaffolded`) 플러그인 파일만 안전하게 삭제하고 핫 언로드합니다."""
    safe_name = sanitize_tool_name(tool_name)
    target_dir = Path(plugins_dir) if plugins_dir else DEFAULT_PLUGINS_DIR
    target_path = (target_dir / f"{safe_name}_tool.py").resolve()
    if not target_path.exists():
        return {"status": "error", "message": f"'{safe_name}_tool.py' 파일을 찾을 수 없습니다."}

    content = target_path.read_text(encoding="utf-8", errors="ignore")
    if SCAFFOLD_MARKER not in content:
        return {
            "status": "error",
            "message": f"'{safe_name}_tool.py'은(는) 스캐폴더로 생성된 파일이 아니므로 안전을 위해 삭제할 수 없습니다.",
        }

    target_path.unlink()
    reload_info: Dict[str, Any] = {}
    if auto_reload and target_dir.resolve() == DEFAULT_PLUGINS_DIR.resolve():
        from tools.registry import registry
        reload_info = registry.auto_discover(force=False)

    return {
        "status": "success",
        "tool_name": safe_name,
        "removed_file": str(target_path),
        "reload_summary": reload_info,
        "message": f"스캐폴딩 플러그인 '{safe_name}_tool.py'를 삭제하고 레지스트리에서 즉시 해제했습니다.",
    }
