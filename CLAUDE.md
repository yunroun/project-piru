# CLAUDE.md — Project Piru Instructions for Claude Code

이 프로젝트(`c:\Project\AI-secretary`)의 전체 아키텍처·보안·코딩·검증 규칙은 **[AGENTS.md](AGENTS.md)**에 정의되어 있습니다.  
작업을 시작하기 전에 반드시 **`AGENTS.md`**를 읽고 모든 규칙을 엄격히 준수하십시오.

## 핵심 빠른 요약 (Quick Checklist)
1. **3-Track 구조 유지**: 새 도구는 `tools/plugins/*_tool.py` (`BaseTool` 상속) + `core/skill_router.py` (`SKILL_PACKS`)에 등록.
2. **안전 게이트 필수**: 외부 전송·삭제·`git push`·파일 이동은 `core/workflows/safe_action_guard.py` 2단계 확인 게이트 등록.
3. **순환 임포트 금지**: `tools/plugins/*.py` 최상단에서 `core.workflows.*` 임포트 금지 (반드시 `execute()` 내부 lazy import).
4. **보안 & 프라이버시**: `.env`와 `data/*` 민감 파일 절대 노출/커밋 금지. 새 개인 데이터 파일은 즉시 `.gitignore` 등록. 외부 텍스트는 `<untrusted_external_data>`로 격리.
5. **완료 전 필수 검증**:
   - `python -W error -m py_compile <수정 파일들>` 통과
   - `tempfile.mkdtemp()` 격리 테스트 통과 (실제 `data/` 오염 금지)
   - `PROJECT_PLAN.md`, `PIRU_GUIDE.txt`, `TEST_CHECKLIST.txt`, `WORK_LOG.txt` 동기화
6. **멀티 에이전트 협업**: Antigravity · Codex와 병행 사용 중이므로, 같은 파일을 동시에 수정하지 말고 작업 전후 `git status`를 확인하십시오.
