"""
tools/plugins/backup_tool.py
피루(Piru) 로컬 데이터(data/) AES-256-GCM 암호화 백업 · 목록 조회 · 무결성 검증 · 안전 복원 도구입니다.
"""

import asyncio
from typing import Any, Dict

from tools.base import BaseTool
from core.encrypted_backup import encrypted_backup


class DataBackupTool(BaseTool):
    @property
    def name(self) -> str:
        return "data_backup"

    @property
    def description(self) -> str:
        return (
            "피루의 로컬 데이터(기억·프로필·지식 금고·할 일·가계부·대화 DB 등 data/ 폴더)를 "
            "AES-256-GCM으로 암호화 압축해 안전 백업 폴더/클라우드에 보관하거나, "
            "백업 목록 조회(list), 무결성 검증(verify), 안전 폴더 복원(restore)을 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["backup", "list", "verify", "restore"],
                    "description": "backup(즉시 암호화 백업), list(백업 목록·정책 확인), verify(복호화·SHA-256 무결성 검증), restore(안전 스테이징 폴더로 복호화 복원)",
                },
                "filename": {
                    "type": "string",
                    "description": "verify 또는 restore 대상 백업 파일명 (비우면 최신 스냅샷 자동 선택)",
                },
                "label": {
                    "type": "string",
                    "description": "backup 시 스냅샷 꼬리표 (예: 'manual', 'before_update', 기본 'manual')",
                },
            },
            "required": ["action"],
        }

    async def execute(
        self,
        action: str = "list",
        filename: str = "",
        label: str = "manual",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            if action == "backup":
                return await asyncio.to_thread(encrypted_backup.create_backup, label or "manual")
            if action == "list":
                res = await asyncio.to_thread(encrypted_backup.list_backups)
                res["message"] = (
                    f"보관 중인 암호화 백업 스냅샷이 총 {res['count']}개 있습니다 "
                    f"(오늘 백업: {'완료' if res['has_today_backup'] else '미실행'}, "
                    f"보존 상한: {res['retention_count']}개, 경로: {res['backup_dir']})."
                )
                return res
            if action == "verify":
                return await asyncio.to_thread(encrypted_backup.verify_backup, filename or None)
            if action == "restore":
                return await asyncio.to_thread(encrypted_backup.restore_backup, filename or None)
            return {"status": "error", "message": f"지원하지 않는 action입니다: {action}"}
        except Exception as e:
            return {"status": "error", "message": f"암호화 백업 처리 중 오류: {e}"}
