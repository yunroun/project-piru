# Project Piru — Multi-Agent Engineering Rules (`AGENTS.md`)

> 이 문서는 **Antigravity · Claude Code · Codex**가 `c:\Project\AI-secretary` (Project Piru)에서 협업할 때 반드시 지켜야 할 공통 규칙과 검증 기준입니다.

---

## 1. 프로젝트 개요 및 기본 원칙
- **프로젝트**: `Project Piru (피루)` — Windows 11 · Python 3.12 · FastAPI + WebSocket 기반 개인 AI 비서 허브
- **사용자 호칭 & 톤**: 피루(어시스턴트)는 사용자를 항상 정중한 한국어 경어로 호칭합니다. **절대 소스 코드에 사용자 실명·호칭·개인 목표를 하드코딩하지 말고 반드시 `.env` (`settings.USER_NAME` / `settings.USER_CALL_NAME`)를 사용하세요.**
- **작업 전 지도 확인**: 코드를 수정하기 전에 [PROJECT_PLAN.md](PROJECT_PLAN.md), [DEV_GUIDE.md](DEV_GUIDE.md), [WORK_LOG.txt](WORK_LOG.txt)를 먼저 참고하여 기존 구조를 파악하십시오.

---

## 2. 아키텍처 핵심 규칙 (3-Track Hybrid Execution)
새 기능을 추가할 때 기존 3트랙 분리를 절대 깨뜨리지 마십시오:
1. **Track 1 — 동적 스킬 & 도구 플러그인 (`tools/plugins/*.py` + `core/skill_router.py`)**
   - 상시 기본기 `CORE_TOOLS` 5종(`google_calendar`, `todo_manager`, `timer_alarm`, `life_codex`, `get_current_datetime`)은 가볍게 유지합니다.
   - 새 도구는 `tools.base.BaseTool`을 상속(`name`, `description`, `parameters_schema`, `async def execute`)하면 `tools/registry.py`가 자동 탐지합니다.
   - `core/skill_router.py`의 `SKILL_PACKS`에 키워드·지침을 등록하십시오. 여러 턴 대화가 이어지는 도구(노션·이메일·깃허브·퀴즈·면접 등)는 `contextual_carryover` 세트에도 추가하십시오.
2. **Track 2 — 결정론적 워크플로우 & 안전 게이트 (`core/workflows/`)**
   - **외부 영향 또는 되돌리기 어려운 동작**(카톡 발송, 이메일 발송, `git push`, GitHub 이슈 생성, 일정 삭제, 폴더 일괄 정리 등)은 반드시 `core/workflows/safe_action_guard.py`의 `is_high_risk()`와 `stage_action()`에 등록해 **2단계 확인 게이트**로 보호하십시오.
   - 안전 게이트 대기 문구는 LLM 환각 방지를 위해 `memory.json`에 저장하지 마십시오.
3. **Track 3 — 온디맨드 일회용 서브에이전트 (`core/subagents/`)**
   - 대용량 리서치·코드 리뷰·GUI 조작처럼 독립 컨텍스트가 필요한 작업만 `workers.py` + `manager.py`에 추가하고, 완료 즉시 소멸(Teardown)되게 유지하십시오.

---

## 3. 보안 · 개인정보 · 프롬프트 인젝션 방어 (절대 엄수)
- **민감 파일 절대 커밋·노출 금지**:
  - `.env`, `data/credentials.json`, `data/token.json`, `data/email_accounts.json`, `data/master_profile.json`, `data/memory.json`, `data/episodic_memory.json`, `data/voiceprint.npy`, `data/my_saju.txt`, `data/my_2027_fortune.txt`, `data/knowledge_vectors.db*`, 기타 `data/*.json`
  - **`data/` 아래 새 개인 데이터 파일(`.json`, `.db` 등)을 만들면 즉시 `.gitignore`에 추가하십시오.**
  - 터미널 출력이나 답변에 API 키·앱 비밀번호·토큰 원문을 절대 출력하지 마십시오.
- **프롬프트 인젝션 격리**:
  - 웹페이지, 이메일, 노션, 구글 문서/시트, 클립보드, 녹취록 등 외부에서 읽어온 모든 텍스트는 반드시 `<untrusted_external_data source="...">...</untrusted_external_data>` 태그로 감싸 반환하십시오.
- **원자적 파일 저장**:
  - `data/` 아래 JSON 상태 파일은 `threading.Lock` + `.tmp` 임시 파일 쓰기 후 `Path.replace()`로 원자적 저장하십시오.

---

## 4. 자주 발생하는 함정 (재발 방지 체크리스트)
1. **순환 임포트(Circular Import) 주의**
   - `tools/plugins/*.py`는 `tools/registry.py` 초기화 시점에 로드됩니다.
   - 플러그인 파일 최상단에서 `core.workflows.*` (내부에서 `tools.registry`를 임포트함)를 임포트하지 말고, 반드시 **`execute()` 함수 내부에서 지연 임포트(lazy import)**하십시오.
2. **비동기 이벤트 루프 블로킹 금지**
   - 네트워크 호출은 `httpx.AsyncClient`를 사용하고, 동기 I/O(`imaplib`, `smtplib`, `sqlite3`, `subprocess`, `googleapiclient`, `psutil`)는 반드시 `await asyncio.to_thread(...)`로 감싸십시오.
3. **무의존성 우선 원칙**
   - 새 pip 패키지를 추가하기 전에 표준 라이브러리, Win32 `ctypes`, `httpx`, `numpy`, `sqlite3`, `BeautifulSoup`, 기존 `google-genai`로 해결 가능한지 먼저 검토하십시오.
4. **Windows 환경 특이사항**
   - PowerShell 5.1 환경에서는 `&&` 대신 `;`를 사용하십시오.
   - 사용자는 **멀티모니터(3대)** 환경이므로 보조 모니터 좌표가 음수일 수 있습니다. `(0, 0)`을 전체 화면 좌상단으로 가정하지 마십시오.
   - Win32 클립보드·한글 입력은 UTF-16LE(`CF_UNICODETEXT`)를 사용해 CP949 깨짐을 방지하십시오.
   - 외부 타임스탬프(이메일 `Date` 헤더 등)는 반드시 **한국 표준시(KST, `UTC+9`)**로 변환해 반환하십시오.
5. **Python 3.11 이하 호환성 주의**
   - f-string 표현식(`{...}`) 내부에 백슬래시(`\`)를 넣지 마십시오.

---

## 5. 작업 완료 전 필수 검증 & 문서 동기화
모든 코드 수정/기능 추가 후 아래 4단계를 반드시 완료하십시오:
1. **컴파일 체크 (경고 0건)**:
   ```powershell
   python -W error -m py_compile <수정한_모든_py_파일>
   ```
2. **격리된 자동 테스트 실행**:
   - 실제 `data/*.json`이나 사용자 클립보드/창을 오염시키지 않도록 `tempfile.mkdtemp()` 임시 경로에서 도구 등록(`ToolRegistry`), `skill_router` 라우팅, 핵심 로직, 안전 게이트를 검증하고 임시 파일을 정리하십시오.
3. **기능 추가 시 문서 4종 업데이트**:
   - `PROJECT_PLAN.md`: 완료 항목 `[x]` 체크
   - `PIRU_GUIDE.txt`: 자연어 사용 예시 추가
   - `TEST_CHECKLIST.txt`: 실전 수동 테스트 체크 항목 추가
   - `WORK_LOG.txt`: 작업 시각과 변경 파일·요약 기록
   *(큰 아키텍처/폴더 구조가 바뀐 경우에만 `DEV_GUIDE.md`도 함께 업데이트)*
4. **Git 충돌·유출 방지 (여러 AI 도구 병행 시 필수!)**:
   - Claude Code · Codex · Antigravity를 번갈아 쓸 때는 **한 작업이 끝날 때마다 `git status` 확인 후 작은 단위로 커밋**해 두십시오.
   - 동시에 두 AI 에이전트가 같은 파일(`core/skill_router.py`, `core/brain.py`, `server.py`, `PROJECT_PLAN.md`)을 동시에 수정하지 않도록 한 번에 한 에이전트씩 작업하십시오.
