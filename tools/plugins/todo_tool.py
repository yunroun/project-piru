"""
tools/plugins/todo_tool.py
피루(Piru) 전담 투두리스트 / 할 일 메모 관리 도구 플러그인입니다.
- 사용자의 할 일 추가(add), 목록 조회(list), 완료 처리(complete), 삭제(delete)
- data/todos.json 영구 파일 저장소 기반 동기화
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional
from tools.base import BaseTool

TODO_FILE_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "todos.json"
_TODO_LOCK = threading.RLock()


@contextmanager
def todo_transaction():
    """Keep hub and offline HUD read/modify/write operations serialized."""
    with _TODO_LOCK:
        if os.name != "nt":
            yield
            return
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateMutexW(None, False, r"Local\PiruTodoStore")
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if kernel.WaitForSingleObject(handle, 3000) not in (0, 0x80):
                raise TimeoutError("할 일 목록을 갱신 중입니다. 다시 시도해 주세요.")
            try:
                yield
            finally:
                kernel.ReleaseMutex(handle)
        finally:
            kernel.CloseHandle(handle)


def save_todos(todos: List[Dict[str, Any]]) -> None:
    """원자적 저장(.tmp → replace)."""
    TODO_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = TODO_FILE_PATH.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(todos, f, ensure_ascii=False, indent=2)
    tmp.replace(TODO_FILE_PATH)


def load_todos() -> List[Dict[str, Any]]:
    """할 일 목록을 읽고, 과거 버전에서 생긴 중복/누락 ID를 고유 ID로 바로잡습니다."""
    try:
        with open(TODO_FILE_PATH, "r", encoding="utf-8") as f:
            todos = json.load(f)
        if not isinstance(todos, list):
            return []
    except Exception:
        return []
    seen, changed = set(), False
    next_id = max((int(t.get("id") or 0) for t in todos if str(t.get("id", "")).isdigit()), default=0) + 1
    for t in todos:
        tid = t.get("id")
        if not str(tid).isdigit() or int(tid) in seen:
            t["id"] = next_id
            next_id += 1
            changed = True
        t["id"] = int(t["id"])
        seen.add(t["id"])
    if changed:
        save_todos(todos)
    return todos


def next_todo_id(todos: List[Dict[str, Any]]) -> int:
    return max((int(t.get("id") or 0) for t in todos), default=0) + 1


def find_todo(todos: List[Dict[str, Any]], ref: str, pending_only: bool = True) -> Dict[str, Any] | None:
    """'2'처럼 숫자면 목록에 보이는 미완료 번호(1부터)로, 아니면 내용 부분 일치로 1건만 찾습니다."""
    ref = (ref or "").strip()
    pool = [t for t in todos if not t.get("completed")] if pending_only else list(todos)
    if not ref:
        return None
    if ref.isdigit():
        idx = int(ref) - 1
        return pool[idx] if 0 <= idx < len(pool) else None
    low = ref.lower()
    exact = [t for t in pool if t["task"].strip().lower() == low]
    if exact:
        return exact[0]
    partial = [t for t in pool if low in t["task"].lower()]
    return partial[0] if partial else None


class TodoTool(BaseTool):
    def __init__(self):
        super().__init__()
        self._ensure_storage()

    def _ensure_storage(self):
        TODO_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not TODO_FILE_PATH.exists():
            with open(TODO_FILE_PATH, "w", encoding="utf-8") as f:
                json.dump([], f, ensure_ascii=False, indent=2)

    def _load_todos(self) -> List[Dict[str, Any]]:
        return load_todos()

    def _save_todos(self, todos: List[Dict[str, Any]]):
        save_todos(todos)

    @property
    def name(self) -> str:
        return "todo_manager"

    @property
    def description(self) -> str:
        return (
            "사용자의 할 일(To-do) 목록을 관리하는 도구입니다.\n"
            "- '오늘 할 일에 00 추가해줘': action='add', task='내용'\n"
            "- '여러 개 할 일/루틴을 한꺼번에 추가해줘': action='add_batch', tasks=['할 일 1', '할 일 2', ...]\n"
            "- '남은 할 일 뭐 있어?', '투두리스트 보여줘': action='list'\n"
            "- '00 할 일 완료했어', '00 끝냈어': action='complete', task='내용 또는 번호'\n"
            "- '00 할 일 지워줘': action='delete', task='내용 또는 번호'"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add", "add_batch", "list", "complete", "delete"],
                    "description": "수행할 작업: 'add'(단건 추가), 'add_batch'(여러 할 일/루틴 한 번에 일괄 추가), 'list'(목록 조회), 'complete'(완료 처리), 'delete'(삭제)"
                },
                "task": {
                    "type": "string",
                    "description": "추가/완료/삭제할 할 일의 내용 또는 목록 번호 (list/add_batch 액션 시 생략 가능)"
                },
                "tasks": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "add_batch 액션 시 한꺼번에 추가할 할 일 문자열 목록"
                }
            },
            "required": ["action"]
        }

    async def execute(self, action: str, task: str = "", tasks: Optional[List[str]] = None, **kwargs) -> Dict[str, Any]:
        from asyncio import to_thread

        return await to_thread(self._execute, action, task, tasks)

    def _execute(self, action: str, task: str, tasks: Optional[List[str]]) -> Dict[str, Any]:
        with todo_transaction():
            return self._execute_locked(action, task, tasks)

    def _execute_locked(self, action: str, task: str, tasks: Optional[List[str]]) -> Dict[str, Any]:
        todos = self._load_todos()
        clean_task = (task or "").strip()

        # 1-B. 여러 할 일 일괄 추가 (add_batch)
        if action == "add_batch":
            items = [str(x).strip() for x in (tasks or []) if str(x).strip()]
            if not items and clean_task:
                items = [line.strip(" -•*\t") for line in clean_task.splitlines() if line.strip(" -•*\t")]
            if not items:
                return {"status": "error", "message": "일괄 추가할 할 일 목록(tasks)이 비어 있습니다."}
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            added = []
            for item in items:
                todos.append({
                    "id": next_todo_id(todos),
                    "task": item,
                    "created_at": now_str,
                    "completed": False,
                })
                added.append(item)
            self._save_todos(todos)
            return {
                "status": "success",
                "message": f"할 일 목록에 {len(added)}건을 한꺼번에 등록했습니다: " + ", ".join(added[:5]) + (" 외" if len(added) > 5 else ""),
                "added_count": len(added),
                "total_count": len([t for t in todos if not t.get("completed", False)]),
            }

        # 1. 할 일 추가
        if action == "add":
            if not clean_task:
                return {"status": "error", "message": "추가할 할 일 내용이 없습니다."}
            
            new_item = {
                "id": next_todo_id(todos),
                "task": clean_task,
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "completed": False
            }
            todos.append(new_item)
            self._save_todos(todos)
            return {
                "status": "success",
                "message": f"할 일 목록에 '{clean_task}'(을)를 성공적으로 등록했습니다.",
                "total_count": len([t for t in todos if not t.get("completed")])
            }

        # 2. 할 일 목록 조회
        elif action == "list":
            pending = [t for t in todos if not t.get("completed", False)]
            completed = [t for t in todos if t.get("completed", False)]
            
            if not todos:
                return {"status": "success", "message": "현재 등록된 할 일이 없습니다. 편안한 휴식을 취하십시오.", "todos": []}

            formatted_pending = [f"{i+1}. {t['task']} (등록: {t.get('created_at', '')})" for i, t in enumerate(pending)]
            
            summary_msg = f"현재 미완료된 할 일이 총 {len(pending)}건 있습니다.\n" + "\n".join(formatted_pending)
            if completed:
                summary_msg += f"\n(완료된 항목: {len(completed)}건)"

            return {
                "status": "success",
                "message": summary_msg,
                "pending_tasks": pending,
                "completed_count": len(completed)
            }

        # 3. 할 일 완료 처리
        elif action == "complete":
            if not clean_task:
                return {"status": "error", "message": "완료 처리할 할 일을 지정해 주십시오."}

            target = find_todo(todos, clean_task)
            if target:
                target["completed"] = True
                target["completed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                self._save_todos(todos)
                return {"status": "success", "message": f"'{target['task']}' 항목을 완료 처리했습니다. 수고하셨습니다!"}
            return {"status": "error", "message": f"'{clean_task}'와 일치하는 미완료 할 일을 찾지 못했습니다."}

        # 4. 할 일 삭제 (한 번에 1건만 — 부분 일치로 여러 항목이 지워지지 않도록)
        elif action == "delete":
            target = find_todo(todos, clean_task) or find_todo(todos, clean_task, pending_only=False)
            if target:
                todos = [t for t in todos if t is not target]
                self._save_todos(todos)
                return {"status": "success", "message": f"'{target['task']}' 할 일 항목을 삭제했습니다."}
            return {"status": "error", "message": f"'{clean_task}' 항목을 찾지 못했습니다."}

        return {"status": "error", "message": f"알 수 없는 액션: {action}"}

