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
7. **역할과 담당 구역 (`AGENTS.md` 6장)**: Claude Code는 시스템운영실입니다. 주 담당은 `core/`(`boot_shell_assets/` 제외)·`server.py`·권한·보안·Windows 통합·`voice/`이고, 다른 실 결과의 코드 리뷰도 맡습니다. 구역 밖 파일은 "넘길 일"로 보고하고 멈추십시오. 실제 허브는 띄우거나 재시작하지 말고 사용자에게 요청하십시오.
8. **런타임 에이전트 체계 (`AGENTS.md` 7장)**: 피루(PIRU, 이 레포)는 PD의 단일 창구인 **총괄 Hub**입니다. 하위 에이전트는 **'루'자 돌림** 코드네임을 쓰며, 1호는 **키루(KIRU) = `C:\Project\AutoQuant`(AutoQuant 2.0, AWS EC2 상주형)**입니다. 하위 에이전트끼리 직접 호출하지 않고 반드시 피루를 경유하며, 상태를 바꾸는 위임은 안전 게이트를 거칩니다. 6장의 '실'(개발 조직)과 혼동하지 마십시오.
