# 🛠️ Project Piru (피루) 혼자 개발하는 개발자 매뉴얼 (`DEV_GUIDE.md`)

이 문서는 **혼자서도 피루의 코드를 이해하고, 새 기능을 붙이고, 오류를 고치고, 안전하게 배포할 수 있도록** 만든 실전 가이드입니다.

---

## 1. 프로젝트 폴더 지도 (어느 파일을 열어야 할까?)

| 경로 | 역할 | 언제 열어보나요? |
| :--- | :--- | :--- |
| `server.py` | 중앙 허브 FastAPI 서버 + 웹 대시보드 UI + 서버 시작(`on_startup`) | 웹 버튼/화면 수정, 새 REST API 추가, 시작 시 백그라운드 서비스 등록 |
| `core/boot_shell_ui.py` · `core/boot_shell_assets/` | 부팅 셸 로컬 세션, 모드 선택 화면, 애니풍 캔버스·SVG 폴백 및 격리된 VRM 렌더러 | 부팅 화면, 아바타, 셸 동작 수정 |
| `tools/boot_shell.py` · `setup_boot_shell.py` | Edge 런처와 Windows 복구, 현재 계정의 수동 Winlogon 셸 등록 | 부팅 전환, 전역 단축키, 등록과 원복 수정 |
| `core/sleep_overlay_ui.py` · `core/sleep_watcher.py` | 절전 오버레이와 Windows 전원 이벤트, 부팅 셸 아바타·인트로 공유 | 절전 안내·브리핑·유휴 감시와 복귀 확인 수정 |
| `core/brain.py` | 중앙 두뇌 (3단계 LLM 폴백, 3-Track 분기, 파일/오디오 첨부 분석) | AI 응답 흐름·프롬프트·모델 우선순위 수정 |
| `core/persona.py` | 피루의 말투·성격·기본 행동 수칙 | 피루의 말투나 기본 원칙을 바꾸고 싶을 때 |
| `core/skill_router.py` | 발화 키워드를 보고 필요한 도구만 동적 장착 (`SKILL_PACKS`) | **새 도구를 만들었을 때 키워드 연결** |
| `core/workflows/` | 결정론적 파이프라인 (`safe_action_guard`, `daily_briefing_flow`, `weekly_review_flow`, `daily_checkin_flow`) | 2단계 확인 게이트 추가, 아침 브리핑/주간 회고 수정 |
| `core/subagents/` | Track 3 일회용 워커 (`workers.py`, `gui_worker.py`, `manager.py`) | 무거운 리서치·코드리뷰·GUI 조작 워커 추가/수정 |
| `core/memory.py` & `episodic_memory.py` | 최근 20건 단기 기억 + 자동 요약 장기 에피소드 기억 | 대화 기억 길이·요약 방식 수정 |
| `core/life_profile.py` | 마스터 프로필 & 능동 업데이트 제안 | 개인 프로필/승인 제안 로직 수정 |
| `core/vector_store.py` | 로컬 SQLite 하이브리드 시맨틱 RAG + 지식 그래프 | 지식 금고 검색 가중치·그래프 유사도 기준 수정 |
| `core/proactive_daemon.py` | 1분마다 도는 백그라운드 능동 알림/루틴/헬스 체크 데몬 | 일정·퀴즈·루틴·PC 과열 같은 자동 알림 추가 |
| `tools/base.py` | 모든 도구 플러그인의 표준 설계도 (`BaseTool`) | 새 도구의 규격을 확인할 때 |
| `tools/registry.py` | `tools/plugins/*.py` 자동 탐지 레지스트리 | 보통 건드릴 필요 없음 (자동 인식!) |
| `tools/plugins/` | **실제 기능 플러그인들이 모여 있는 곳 (28종+)** | **새 기능 추가 및 개별 기능 수정의 90%가 여기서 일어남** |
| `data/` | 로컬 개인 데이터·토큰·JSON 저장소 (`.gitignore`로 GitHub 차단) | 데이터 초기화/확인 시 |

---

## 2. 피루가 질문을 처리하는 순서 (3-Track 흐름)

사용자가 메시지를 보내면 `core/brain.py`의 `think_and_reply_stream()`이 **위에서 아래로** 순서대로 확인합니다:

1. **Track 2-A (안전 확인 게이트)**: 직전에 보류된 위험 작업(카톡·메일·푸시·삭제·파일정리)에 대한 `"응 / 취소"` 응답인가?
2. **Track 2-A2 (프로필 제안 응답)**: 마스터 프로필 업데이트 제안에 대한 `"응 / 괜찮아"` 응답인가?
3. **Track 2-B/C/D (정형 워크플로우)**: 아침 브리핑 / 주간 회고 / 1분 하루 마감 키워드인가?
4. **Track 3 (일회용 서브에이전트)**: `subagent_manager.detect_worker()`에 걸리는 중량 작업(심층 조사·코드 리뷰·GUI 조작)인가?
5. **Track 1 (기본 대화 & 동적 도구 실행)**:
   - 상시 기본기 5종(`google_calendar`, `todo_manager`, `timer_alarm`, `life_codex`, `get_current_datetime`)은 항상 장착
   - `skill_router.route()`가 발화 키워드(+ 직전 4턴 맥락)에 맞는 전문 도구만 추가 장착 → Gemini 호출 → 도구 실행 → 답변 반환

---

## 3. 새 기능(도구) 추가하는 3단계 공식 (복붙 템플릿)

피루에 새 능력을 붙일 때는 `server.py`나 `brain.py`를 건드릴 필요가 없습니다. **딱 2군데(위험 동작이면 3군데)**만 작업하세요.

### Step 1. `tools/plugins/my_feature_tool.py` 파일 만들기
아래 템플릿을 복사해 `tools/plugins/` 안에 저장하면 `tools/registry.py`가 **서버 재시작 시 자동으로 인식**합니다.

```python
"""
tools/plugins/my_feature_tool.py
새 기능 설명
"""

from typing import Any, Dict
from tools.base import BaseTool


class MyFeatureTool(BaseTool):
    @property
    def name(self) -> str:
        # 영문 소문자 + 언더바 고유 이름 (skill_router와 똑같이 맞춰야 함!)
        return "my_feature"

    @property
    def description(self) -> str:
        # AI가 언제 이 도구를 호출할지 판단하는 설명문 (구체적일수록 정확함)
        return "OO 기능을 수행하는 도구입니다. action='run'으로 실행합니다."

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["run", "list"],
                    "description": "'run'(실행) 또는 'list'(목록)",
                },
                "query": {
                    "type": "string",
                    "description": "처리할 입력값",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "run").strip().lower()
        query = str(kwargs.get("query") or "").strip()

        # 여기에 실제 파이썬 로직 작성 (오래 걸리는 동기 작업은 asyncio.to_thread 사용)
        return {
            "status": "success",
            "message": f"'{query}'에 대한 {action} 작업을 완료했습니다.",
        }
```

### Step 2. `core/skill_router.py`의 `SKILL_PACKS` 리스트에 키워드 연결
`SKILL_PACKS` 맨 아래에 아래 블록을 추가합니다:

```python
    SkillPack(
        name="my_feature_skill",
        description="내 새 기능 설명",
        tools=["my_feature"],  # Step 1의 name()과 정확히 일치!
        keywords=["내기능", "키워드1", "키워드2"],
        instructions=(
            "[장착 스킬: my_feature_skill]\n"
            "- 사용자가 OO을 요청하면 반드시 `my_feature` 도구를 호출하십시오."
        ),
    ),
```
*(대화가 여러 턴 이어지는 도구라면 `route()` 안의 `contextual_carryover` 세트에도 `"my_feature_skill"`을 추가하세요.)*

### Step 3. (선택) 외부 발송·삭제·파일 이동 같은 위험 동작이면 안전 게이트 걸기
`core/workflows/safe_action_guard.py`의 `is_high_risk()`에 2줄 추가:
```python
        if tool_name == "my_feature" and action == "dangerous_action":
            return True
```
그리고 바로 아래 `stage_action()`에 미리보기 문구(`elif tool_name == "my_feature": ...`)를 넣어주면 2단계 확인 게이트가 자동 작동합니다.

---

## 4. 백그라운드 자동 알림 추가하는 법

피루가 먼저 말을 걸게(웹 황금 카드 + 텔레그램/디스코드 푸시) 하려면 어디서든 `event_bus`에 발행하면 됩니다:

```python
from core.event_bus import event_bus

await event_bus.publish(
    topic="proactive.alert",
    source="my_feature",
    payload={
        "title": "🔔 알림 제목",
        "message": "사용자에게 전할 내용",
    },
)
```
주기적 점검(예: 매 분, 특정 시각)이 필요하면 `core/proactive_daemon.py`의 `check_once()`에 `await self._check_my_feature(now)`를 추가하세요.

---

## 5. 자주 만나는 오류 1분 디버깅 체크리스트

| 증상 | 가장 흔한 원인 | 해결 방법 |
| :--- | :--- | :--- |
| 새 도구를 만들었는데 피루가 아예 모름 | 문법 오류로 `registry` 로드 실패, 또는 `skill_router` 키워드 누락 | 1) `python -W error -m py_compile tools/plugins/파일.py`<br>2) `server.py` 시작 로그에 `[ToolRegistry] 새로운 도구 장착 완료: '도구명'`이 뜨는지 확인<br>3) 질문 시 `[Track 1 SkillRouter] 활성 도구`에 들어갔는지 확인 |
| 피루가 도구를 안 부르고 아는 척 지어냄(환각) | 이전 대화에 잘못된 답변이 남아있거나 `instructions`가 약함 | 1) 웹 상단 `[🔄 새 대화]` 클릭<br>2) `skill_router.py`의 `instructions`에 `"반드시 OO 도구를 호출하십시오"` 명시 |
| JSON 파일에 빨간 줄이 뜨고 로드 실패 | `.json` 파일에 `//` 주석 또는 마지막 쉼표(`,`)가 들어감 | 주석 제거 (계정 끄기는 `"enabled": false` 사용) |
| 구글 캘린더/드라이브/시트 인증 오류 | `data/token.json` 만료 또는 새 API 스코프 누락 | 터미널에서 `python authenticate_google.py` 1회 재실행 |
| `Address already in use (8088)` | 이전 `server.py`가 백그라운드에 남아 있음 | 기존 터미널 창 `Ctrl+C`로 종료 후 다시 실행 |

---

## 6. 혼자 개발할 때 꼭 지키는 4대 안전 습관

1. **수정 전 Git 세이브포인트 만들기**
   ```powershell
   git status
   git add -A
   git commit -m "chore: checkpoint before new feature"
   ```
   *(코드가 꼬였을 때 한 파일만 되돌리기: `git checkout -- 경로/파일명.py`)*
2. **수정 후 문법 1초 검증**
   ```powershell
   python -W error -m py_compile 수정한파일.py
   ```
3. **민감정보 유출 방지 (절대 커밋 금지)**
   - `.env`, `data/credentials.json`, `data/token.json`, `data/email_accounts.json`, `data/master_profile.json`, `data/memory.json` 등은 `.gitignore`에 막혀 있습니다.
   - GitHub에 푸시하기 전에는 항상 `git status`로 민감 파일이 목록에 없는지 한 번만 눈으로 확인하세요. (또는 피루에게 *"깃허브 상태 확인하고 민감파일 없는지 봐줘"*라고 시키세요!)
4. **피루 자체를 개발 파트너로 쓰기**
   - 코드 고친 뒤 피루에게 *"방금 바뀐 git diff 코드 리뷰해줘"* (`CodeReviewWorker`)
   - 터미널에 빨간 에러가 뜨면 *"지금 화면 에러 로그 원인 분석해줘"* (`screen_reader`)

---

## 7. 외부 무료 AI(Gemini / ChatGPT 등)에게 피루 기능을 부탁할 때 복붙 프롬프트

제가 없을 때 다른 무료 AI에게 피루용 새 도구를 짜달라고 할 때 아래 문구를 맨 앞에 붙여 주시면, 피루 구조에 100% 호환되는 코드를 바로 받을 수 있습니다:

```text
나는 Python FastAPI 기반 개인 AI 비서 'Project Piru'를 개발 중이다.
아래 규격에 정확히 맞춰 새 도구 플러그인 1개(tools/plugins/xxx_tool.py)와
core/skill_router.py에 추가할 SkillPack 코드를 작성해 줘.

[규격]
1. tools.base.BaseTool을 상속하고 name, description, parameters_schema, async def execute(self, **kwargs) -> Dict[str, Any]를 구현할 것.
2. 블로킹 I/O나 네트워크 요청은 httpx.AsyncClient 또는 asyncio.to_thread()를 사용할 것.
3. 외부에서 읽어온 본문 텍스트는 프롬프트 인젝션 방어를 위해 <untrusted_external_data> 태그로 감싸 반환할 것.
4. 개인 데이터 파일은 data/ 폴더에 원자적(.tmp -> replace)으로 저장하고, .gitignore에 추가할 파일명도 알려줄 것.

[만들고 싶은 기능]
여기에 원하는 기능을 적으세요!
```
