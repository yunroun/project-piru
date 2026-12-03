# 🤖 Project Piru (피루) — Adaptive 3-Track Personal AI Agent Platform

> **무중단 3단계 LLM 페일오버 · 적응형 3트랙 실행 엔진 · MCP 클라이언트 · 실시간 토큰/비용/Failover 모니터링 · OS 레벨 Computer-Use GUI 에이전트 · 멀티 디바이스(PC · 웹 · 모바일 PWA · 워치 · 데스크탑 HUD · 음성) 연동을 통합한 개인용 AI 비서 플랫폼**

---

## 1. 핵심 설계 철학

개인용 AI 비서를 실제 일상 도구로 구축할 때 마주하는 네 가지 구조적 한계를 정면으로 해결하도록 설계했습니다.

1. **단일 클라우드 의존성(SPOF) 제거**: API 과부하(503/429)나 오프라인 환경에서도 **Tier 1(Gemini 서킷 브레이커) → Tier 2(예비 클라우드) → Tier 3(로컬 Ollama)** 3단계 무중단 페일오버로 대화가 끊기지 않습니다.
2. **적응형 3트랙 실행(Adaptive 3-Track Execution)**:
   - **Track 1 (동적 스킬 로더)**: 상시 기본기 도구 + 의도 기반 스킬 팩을 0.001초 내 동적 마운트해 40개 이상의 도구를 프롬프트 비대화 없이 정확히 라우팅합니다.
   - **Track 2 (결정론적 코드 워크플로우)**: 아침 브리핑, 주간 회고, 하루 마감 체크인, 씬(Scene) 자동화, 고위험 2단계 안전 확인 게이트를 예측 가능한 코드 파이프라인으로 실행합니다.
   - **Track 3 (온디맨드 일회용 서브에이전트)**: 심층 리서치, 코드 리뷰, 학업·커리어 코칭, OS GUI 조작, **Writer + Critic 교차 검증**처럼 무거운 작업만 독립 워커로 스폰하고 완료 즉시 소멸합니다.
3. **프라이버시 & 다계층 보안 가드레일**:
   - **접점별 세분화 권한 정책(Permission Tiers)**: PC 로컬(`full`) / 모바일·사설망(`standard`) / 외부 원격(`read_only`) / 메신저·자동화(`standard`) 차등 적용 및 원격 자가 권한 상승 차단.
   - 외부 웹·메일·노션·MCP 본문 `<untrusted_external_data>` 격리(간접 프롬프트 인젝션 방어), **AES-256-GCM 암호화 자동 백업**, `.env` 기반 사용자 정보 완전 분리.
4. **개방형 확장성**:
   - **MCP(Model Context Protocol) 클라이언트**(표준 JSON-RPC 2.0 `stdio` + `http`/SSE)와 **플러그인 실시간 핫 리로드 & `BaseTool` 자동 스캐폴더**로 서버 재시작 없이 무한히 기능을 확장할 수 있습니다.

---

## 2. 시스템 아키텍처

```mermaid
flowchart TD
    UI["입력 접점: Web Dashboard (/) · Mobile PWA (/mobile) · Alt+Space Spotlight · Desktop HUD · Wake-Word Voice · Telegram/Discord"]
    UI --> Hub["Central Hub (FastAPI + WebSocket + EventBus + ProactiveDaemon)"]
    Hub --> Perm["Permission Tiers (pc_local / mobile_lan / remote_external / messenger / automation)"]

    Perm --> Brain["3-Tier Resilient LLM Engine\nTier 1: Gemini 서킷 브레이커 -> Tier 2: Secondary Cloud -> Tier 3: Local Ollama"]
    Brain --> Tele["LLM Telemetry Store (SQLite WAL) -> /monitor Dashboard"]
    Brain --> Router{"Adaptive 3-Track Router"}

    Router -- "Track 1: 동적 스킬" --> T1["40+ 로컬 플러그인 (핫 리로드 + 자동 스캐폴더)\n+ 외부 MCP 서버 도구 (stdio / http)"]
    Router -- "Track 2: 정형 루틴·안전" --> T2["통합 브리핑 · 주간 회고 · 하루 마감 · 씬 자동화 · 2단계 안전 확인 게이트"]
    Router -- "Track 3: 격리 워커" --> T3["DeepResearch · CodeReview · StudyCoach · GUIAction · Writer+Critic 교차 검증"]
```

---

## 3. 주요 기능 요약

### 🧠 코어 엔진 · 확장성 · 보안
- **3단계 무중단 두뇌 & 서킷 브레이커** (`core/brain.py`): 429/503/타임아웃 즉시 우회 쿨다운, 2단계 Function Calling + Tier 2/3 비상 폴백.
- **MCP (Model Context Protocol) 클라이언트** (`core/mcp_client.py`, `/mcp/*`): 외부 SDK 없이 순수 JSON-RPC 2.0 `stdio`·`http`/SSE 지원, `data/mcp_servers.json` 핫 리로드, `<untrusted_external_data>` 격리.
- **토큰 · API 비용 · Failover 모니터링 대시보드** (`core/llm_telemetry.py`, `core/telemetry_ui.py`, `/monitor`): 일별·모델별 호출량/토큰/예상 비용(USD·KRW)/평균·P95 응답 속도, 실시간 서킷 브레이커 상태, Tier 1→2→3 전환 타임라인 시각화.
- **도구 플러그인 핫 리로드 & 자동 스캐폴더** (`tools/registry.py`, `core/plugin_scaffolder.py`, `/plugins/*`): `tools/plugins/*.py` 추가·수정·삭제 3초 자동 반영, `SkillRouter` 동적 동기화, *"새 도구 뼈대 만들어줘"*로 `BaseTool` 템플릿 자동 생성 및 즉시 장착.
- **로컬 데이터 AES-256-GCM 암호화 자동 백업** (`core/encrypted_backup.py`, `/backup/*`): `data/` 전체 및 실행 중 SQLite WAL DB 안전 스냅샷, 일일 자동 백업, 클라우드 폴더 미러링, SHA-256 무결성 검증 및 Zip-Slip 차단 안전 복원.
- **접점별 세분화 권한 정책** (`core/permissions.py`, `/permissions/*`): 5개 접점 × 3단계 등급(`read_only` < `standard` < `full`) 강제 적용 및 차단 감사 로그.
- **멀티 에이전트 교차 검증 (Writer + Critic)** (`core/subagents/writer_critic.py`, `/subagents/writer-critic`): 문서·의사결정·코드 영역별 루브릭, 독립 Critic JSON 채점 + 코드 정적 보안 스캔, 필요 시 자동 최종 개정.

### 📚 지식 · 기억 · 생산성 · 개발
- **하이브리드 시맨틱 RAG & 인터랙티브 지식 그래프** (`core/vector_store.py`, `core/knowledge_graph_ui.py`, `/knowledge/graph`): SQLite 벡터 검색 + 키워드 하이브리드 검색, 순수 Canvas Force-Directed 지식 그래프 뷰어.
- **3계층 기억 체계**: 전 기기 통합 최근 기억(`memory.py`) + 에피소드 기억 자동 압축(`episodic_memory.py`) + 장기 마스터 프로필(`life_profile.py`) + SQLite 전체 대화 스레드 아카이브·검색·Markdown/PDF 내보내기(`conversation_archive.py`, `chat_export.py`).
- **외부 서비스 양방향 연동**: 다중 이메일(Gmail/Naver IMAP·SMTP), Notion, Google Workspace(Drive/Docs/Sheets/Calendar), GitHub(로컬 Git + 원격 이슈/CI), 텔레그램·디스코드 양방향 브리지.
- **학습·커리어·회의록·웹 아카이빙**: 간격 반복 오답 퀴즈(`study_quiz_tool.py`), 이력서·모의면접 코치(`career_coach_tool.py`), 오디오 회의록 전사·액션아이템 자동 등록(`meeting_notes_tool.py`), 유튜브 자막·웹 아티클 원클릭 스크랩(`web_archiver_tool.py`).

### 💻 PC 자동화 · 일상 케어 · 스마트홈
- **OS 레벨 범용 GUI 에이전트** (`core/gui_driver.py`, `core/subagents/gui_worker.py`): Windows UI Automation + 활성 창 핀포인트 캡처 + Win32 유니코드 입력.
- **PC 생산성 스위트**: 딥 워크 방해 금지 실드(`core/deep_work.py`), 클립보드 스마트 감시(`core/clipboard_watcher.py`), 스마트 파일 정리 & 되돌리기(`file_organizer_tool.py`), 작업 모드별 창 레이아웃(`window_layout_manager`), PC 리소스 헬스 모니터(`system_monitor_tool.py`), 커스텀 매크로 루틴(`routine_tool.py`).
- **일상 라이프 매니저**: 영수증 OCR 가계부·정기 구독 알림(`finance_ledger_tool.py`), 수분·복약·운동 웰니스 트래커(`wellness_tracker_tool.py`), 택배 배송 추적(`parcel_tracker_tool.py`), 외출 코디·우산·미세먼지 브리핑(`outfit_tool.py`), 스마트홈(Home Assistant/SmartThings)·스마트 TV(WoL)·씬 자동화(`scene_flow.py`).

### 📱 UI/UX · 멀티 디바이스 · 음성
- **웹 대시보드 (`/`)**: 주제별 대화 스레드 패널, 통합 라이프 커맨드 센터(날씨·일정·할 일·뽀모도로·워치 건강·하루 마감), 12종 표정 반응형 SVG 아바타(`presence.py`), 4종 원클릭 페르소나 모드 스위처(기본 비서·엄격한 코치·영어 회화 튜터·브레인스토밍).
- **모바일 설치형 PWA (`/mobile`)**: 백그라운드 Web Push(VAPID), 스마트폰 실시간 카메라 비전 6모드(`/vision/*`), 위치 지오펜싱 자동화(`/location/*`), PC↔폰 클립보드·파일 텔레포트(`/teleport/*`).
- **데스크탑 투명 스마트 캘린더 HUD (`tools/desktop_hud.py`)**: 구글 캘린더 실시간 양방향 동기화 + 인터랙티브 할 일·뽀모도로·퀵 메모 위젯 패널 + Win32 단일 인스턴스 잠금.
- **실시간 음성 파이프라인 (`voice/`)**: 오프라인 개인 템플릿 웨이크워드("피루야") + Gemini Native Audio STT(Whisper 오프라인 백업) + Edge-TTS(SAPI 폴백) + 96차원 MFCC 화자 인증 + Barge-In 중단.

---

## 4. 디렉터리 구조

```text
AI-secretary/
├── server.py                      # FastAPI + WebSocket 중앙 허브 & 웹 대시보드 (/, /mobile, /monitor, /knowledge/graph)
├── piru_launcher.py               # 원클릭 통합 런처 & 30초 헬스체크 워치독
├── setup_autostart.py             # Windows 부팅 백그라운드 자동 실행 등록기
├── setup_remote_access.py         # 모바일 원격 접속 진단 & 인증 토큰 발급기
├── core/
│   ├── brain.py                   # 3단계 Failover & 3트랙 통합 사고 엔진
│   ├── config.py                  # .env 기반 설정 (사용자 호칭·API 키·백업 정책 등)
│   ├── skill_router.py            # [Track 1] 의도 기반 동적 스킬 로더
│   ├── workflows/                 # [Track 2] 브리핑 · 주간 회고 · 하루 마감 · 씬 · 안전 확인 게이트
│   ├── subagents/                 # [Track 3] DeepResearch · CodeReview · StudyCoach · GUIAction · WriterCritic
│   ├── mcp_client.py              # 표준 JSON-RPC 2.0 MCP 클라이언트 (stdio / http)
│   ├── llm_telemetry.py           # SQLite(WAL) 토큰 · API 비용 · Failover 텔레메트리 엔진
│   ├── telemetry_ui.py            # /monitor 웹 모니터링 대시보드 UI
│   ├── encrypted_backup.py        # AES-256-GCM 로컬 데이터 암호화 백업 · 검증 · 복원 엔진
│   ├── permissions.py             # 접점별 세분화 권한 정책 (Permission Tiers)
│   ├── plugin_scaffolder.py       # BaseTool 플러그인 자동 스캐폴더
│   ├── vector_store.py            # SQLite 하이브리드 시맨틱 RAG & 지식 그래프
│   ├── conversation_archive.py    # 전체 대화 스레드 SQLite 아카이브 & 검색
│   ├── command_center.py          # 통합 라이프 커맨드 센터 데이터 집계
│   ├── presence.py / avatar_ui.py # 상태 반응형 SVG 아바타 엔진
│   ├── modes.py / mode_ui.py      # 4종 페르소나 모드 스위처
│   ├── mobile_pwa.py / web_push.py# 설치형 모바일 PWA & VAPID 웹 푸시
│   ├── camera_vision.py           # 스마트폰 실시간 카메라 비전 6모드
│   ├── geofence.py / teleport.py  # 위치 지오펜싱 & PC↔폰 텔레포트
│   ├── telegram_bridge.py / discord_bridge.py
│   └── proactive_daemon.py        # 능동형 스케줄러 데몬 (일정·구독·피로도·일일 자동 백업 등)
├── tools/
│   ├── base.py / registry.py      # BaseTool 규격 & 실시간 핫 리로드 레지스트리
│   ├── spotlight.py               # Alt+Space 스팟라이트 & 미니 타이머 HUD
│   ├── desktop_hud.py / hud_widgets.py # 바탕화면 투명 캘린더 & 인터랙티브 위젯 HUD
│   └── plugins/                   # 40+ 독립 도구 플러그인
└── voice/
    ├── wake_word.py / enroll_wakeword.py # 오프라인 개인 템플릿 웨이크워드
    ├── stt.py / tts.py            # Gemini Native STT(+Whisper) & Edge-TTS(+SAPI)
    ├── speaker_verify.py / enroll_voice.py # 96차원 MFCC 화자 인증
    └── voice_client.py            # 실시간 음성 대화 클라이언트
```

---

## 5. 빠른 시작 (Quick Start)

```bash
# 1. 의존성 설치
pip install -r requirements.txt

# 2. 환경 변수 설정 (.env.example 복사 후 GEMINI_API_KEY 및 본인 호칭 입력)
cp .env.example .env

# 3. 중앙 허브 서버 단독 실행
#    - 웹 대시보드: http://127.0.0.1:8088
#    - LLM 모니터: http://127.0.0.1:8088/monitor
#    - 지식 그래프: http://127.0.0.1:8088/knowledge/graph
#    - 모바일 PWA:  http://127.0.0.1:8088/mobile
python server.py

# 또는 서버 + 스팟라이트 + 음성 대화 원클릭 통합 실행
python piru_launcher.py
```

### 보안 및 개인정보 안내
- 모든 개인 데이터(`data/*.json`, `data/*.db`, `data/knowledge/`, `data/backups/`, `.env`, `data/mcp_servers.json`)는 `.gitignore`로 Git 추적에서 완전히 제외되어 있습니다.
- 사용자 호칭(`USER_NAME`, `USER_CALL_NAME`), 목표(`USER_GOAL`), 백업 암호(`BACKUP_PASSPHRASE`)는 로컬 `.env`에서만 로드되며, 초기 실행 시 필요한 데이터 파일은 자동으로 생성됩니다.
