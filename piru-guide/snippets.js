// 2026-12-09 source snapshot (auto-synced by tools/sync_guide_snippets.py).
const snippets = {
  "console-python": [
    "tools/boot_shell.py",
    193,
    "def console_python() -> str:\n    \"\"\"허브용 콘솔 python.exe. 셸은 pythonw.exe(콘솔 없음)로 실행되는데, 콘솔 없는 허브가\n    powershell·cmd·nvidia-smi 같은 콘솔 프로그램을 부르면 그때마다 새 창이 떠 셸을 가립니다.\n    콘솔 python.exe를 CREATE_NO_WINDOW로 띄우면 허브가 '숨은 콘솔'을 갖고 자식들도 그 콘솔을 물려받아 창이 뜨지 않습니다.\"\"\"\n    executable = Path(sys.executable)\n    if executable.name.casefold() == \"pythonw.exe\":\n        console = executable.with_name(\"python.exe\")\n        if console.is_file():\n            return str(console)\n    return str(executable)"
  ],
  "datetime-class": [
    "tools/plugins/datetime_tool.py",
    10,
    "class DateTimeTool(BaseTool):\n    @property\n    def name(self) -> str:\n        return \"get_current_datetime\"\n\n    @property\n    def description(self) -> str:\n        return \"현재의 정확한 날짜, 시간, 요일을 조회합니다. 사용자가 '오늘 며칠이야?', '지금 몇 시야?', '무슨 요일이야?' 등을 물어볼 때 사용합니다.\"\n\n    @property\n    def parameters_schema(self) -> Dict[str, Any]:\n        return {\n            \"type\": \"object\",\n            \"properties\": {},\n            \"required\": []\n        }"
  ],
  "chat-request": [
    "server.py",
    1952,
    "class ChatRequest(BaseModel):\n    message: str\n    session_id: str = \"default_device\"\n    target_device: Optional[str] = None"
  ],
  "gitignore": [
    ".gitignore",
    1,
    "# Python & Environments (라이브러리/가상환경 제외 -> requirements.txt로 재현)\n__pycache__/\n*.py[cod]\n*$py.class\n*.egg-info/\n.venv/\nvenv/\nenv/\n\n# Secrets & Credentials (절대 커밋 금지)\n.env\ndata/credentials.json\ndata/token.json\ndata/email_accounts.json\ndata/mcp_servers.json"
  ],
  "server-run": [
    "server.py",
    2470,
    "if __name__ == \"__main__\":\n    import os\n    import socket\n    import sys\n\n    disable_powershell_quick_edit()\n\n    # 이미 커스텀 셸이나 다른 터미널에서 8088 포트로 허브 서버가 실행 중이면 WinError 10013 대신 친절하게 안내\n    try:\n        with socket.create_connection((\"127.0.0.1\", settings.SERVER_PORT), timeout=0.35):\n            print(\n                f\"[{settings.BOT_NAME}] 중앙 허브 서버가 이미 실행 중입니다! \"\n                f\"(http://127.0.0.1:{settings.SERVER_PORT})\"\n            )\n            print(\"브라우저에서 위 주소로 바로 접속하시면 됩니다. (중복 실행을 건너뜁니다.)\")\n            sys.exit(0)\n    except OSError:\n        pass\n\n    import uvicorn\n    no_reload = os.getenv(\"PIRU_NO_RELOAD\", \"\").lower() in (\"1\", \"true\", \"yes\")\n    bind_host = effective_bind_host(settings.SERVER_HOST, settings.PIRU_ACCESS_TOKEN)\n    if bind_host != settings.SERVER_HOST.strip():\n        print(\n            f\"[{settings.BOT_NAME} Security] PIRU_ACCESS_TOKEN 미설정 -> SERVER_HOST={settings.SERVER_HOST} 대신 \"\n            \"127.0.0.1 전용으로 바인딩합니다. (LAN·모바일 원격 접속 비활성)\"\n        )\n    elif settings.PIRU_ACCESS_TOKEN and len(settings.PIRU_ACCESS_TOKEN) < MIN_TOKEN_LENGTH:\n        print(f\"[{settings.BOT_NAME} Security] 경고: PIRU_ACCESS_TOKEN이 {MIN_TOKEN_LENGTH}자보다 짧습니다. 더 긴 무작위 토큰을 권장합니다.\")\n    print(f\"[{settings.BOT_NAME}] 중앙 허브 서버를 시작합니다. (http://{bind_host}:{settings.SERVER_PORT})\")\n    uvicorn.run(\n        \"server:app\",\n        host=bind_host,\n        port=settings.SERVER_PORT,\n        reload=not no_reload,\n        reload_dirs=[\"core\", \"tools\"],\n        reload_includes=[\"*.py\"],"
  ],
  "health-route": [
    "server.py",
    1961,
    "@app.get(\"/health\")\ndef health_check(request: Request):\n    # 공개 경로이므로 원격에는 온라인 여부만 알려 주고 기기 목록·모델명은 숨깁니다.\n    if not is_local_peer(request.client.host if request.client else \"\", lower_headers(request.headers.raw)):\n        return {\"status\": \"online\"}\n    return {\n        \"status\": \"online\",\n        \"bot_name\": settings.BOT_NAME,\n        \"model\": settings.DEFAULT_MODEL,\n        \"connected_devices\": list(manager.active_connections.keys())\n    }"
  ],
  "mount": [
    "server.py",
    43,
    "    allow_headers=[\"Authorization\", \"Content-Type\"],\n)\n# 네트워크 경계: 모든 HTTP·WebSocket에 기본 적용 (마지막에 추가한 미들웨어가 가장 바깥에서 먼저 실행됨)\napp.add_middleware(\n    HubAuthMiddleware,\n    token_getter=lambda: settings.PIRU_ACCESS_TOKEN,\n    port_getter=lambda: settings.SERVER_PORT,\n)\napp.include_router(create_boot_shell_router(guard=SafeActionGuard()))\napp.include_router(create_sleep_overlay_router(sleep_watcher.handle_overlay_event, sleep_watcher.get_status, sleep_watcher.can_open_workspace))\n\nbrain = PiruBrain()"
  ],
  "chat": [
    "server.py",
    2309,
    "@app.post(\"/chat\", dependencies=[Depends(verify_access_token)])\nasync def chat_endpoint(req: ChatRequest, request: Request):\n    from core.workflows.repair_feedback import is_repair_command\n\n    repair_command = is_repair_command(req.message)\n    if repair_command:\n        _require_local(request)\n    if req.session_id == \"voice_pc\" and is_sleep_voice_command(req.message):\n        _require_local(request)\n        started = await asyncio.to_thread(sleep_watcher.trigger_sleep_sequence, reason=\"voice_command\")\n        reply = \"잠시 쉬고 있겠습니다.\" if started else \"절전 오버레이를 시작하지 못했습니다.\"\n        return {\"reply\": reply, \"target_device\": req.session_id}\n\n    from core.permissions import permission_manager, resolve_client_host\n    client_host = resolve_client_host(request.client.host if request.client else \"\", request.headers)\n    permission_manager.register_session(req.session_id, client_host=client_host)\n    if not repair_command and req.target_device and req.target_device in manager.active_connections and req.target_device != req.session_id:\n        await manager.send_to_device(req.target_device, {\n            \"type\": \"device_command\",\n            \"from_device\": req.session_id,\n            \"message\": req.message,\n        })\n    reply = await brain.think_and_reply(req.message, session_id=req.session_id)"
  ],
  "ws-open": [
    "server.py",
    1742,
    "            function connectWebSocket() {\n                ws = new WebSocket(wsUrl);\n\n                ws.onopen = () => {\n                    console.log(\"[Piru WebSocket] 서버 연결 성공\");\n                    if (connBadge) {\n                        connBadge.textContent = \"Online\";\n                        connBadge.style.color = \"#3fb950\";\n                    }\n                };"
  ],
  "ws-send": [
    "server.py",
    1915,
    "                // 웹소켓 메시지 전송\n                ws.send(JSON.stringify({ message: text, thread_id: activeThreadId }));\n                userInput.value = \"\";\n                resizeInput();"
  ],
  "ws-thread": [
    "server.py",
    2410,
    "            user_msg = data.get(\"message\", \"\").strip()\n            target_device = data.get(\"target_device\")\n            repair_command = is_repair_command(user_msg)\n            if repair_command:\n                origin = websocket.headers.get(\"origin\")\n                scheme = \"https\" if websocket.url.scheme == \"wss\" else \"http\"\n                if (not is_loopback_host(ws_host) or not is_loopback_host(websocket.url.hostname)\n                        or (origin and origin != f\"{scheme}://{websocket.url.netloc}\")):\n                    await websocket.send_json({\"type\": \"stream_chunk\", \"chunk\": \"교정 기록과 수정안은 이 PC의 로컬 피루에서 열어 주세요.\"})\n                    await websocket.send_json({\"type\": \"stream_end\"})\n                    continue\n            # [5-7] 클라이언트가 보고 있는 스레드로 맥락을 맞춤 (탭 여러 개·재접속 시에도 일관성 유지)\n            if user_msg and data.get(\"thread_id\"):\n                memory.set_active_thread(device_id, str(data.get(\"thread_id\")))"
  ],
  "ws-display": [
    "server.py",
    1779,
    "                    if (data.type === \"stream_chunk\") {\n                        if (!currentPiruMsgElement) {\n                            currentPiruMsgElement = document.createElement(\"div\");\n                            currentPiruMsgElement.className = \"message piru-msg\";\n                            currentPiruRawText = \"\";\n                            chatBox.appendChild(currentPiruMsgElement);\n                        }\n                        currentPiruRawText += data.chunk;\n                        currentPiruMsgElement.innerHTML = `<div class=\"piru-label\">피루 (Piru)</div>` + renderSafeMarkdown(currentPiruRawText);\n                        chatBox.scrollTop = chatBox.scrollHeight;\n                    } else if (data.type === \"stream_end\") {\n                        const spokenText = currentPiruRawText;\n                        currentPiruMsgElement = null;\n                        currentPiruRawText = \"\";\n                        sendBtn.disabled = false;\n                        userInput.disabled = false;\n                        stopBtn.style.display = \"none\";\n                        userInput.focus();"
  ],
  "collect": [
    "core/brain.py",
    1068,
    "    async def think_and_reply(self, user_message: str, session_id: str = \"default\") -> str:\n        full_reply = \"\"\n        async for chunk in self.think_and_reply_stream(user_message, session_id=session_id):\n            full_reply += chunk\n        return full_reply"
  ],
  "stream": [
    "server.py",
    2432,
    "            if user_msg:\n                if not repair_command:\n                    print(f\"\\n[Hub Message from '{device_id}'] > {user_msg}\")\n                _register_ws_surface()\n                # 피루 실시간 스트리밍 답변 생성\n                async for chunk in brain.think_and_reply_stream(user_msg, session_id=device_id):\n                    await websocket.send_json({\n                        \"type\": \"stream_chunk\",\n                        \"chunk\": chunk\n                    })\n                await websocket.send_json({\"type\": \"stream_end\"})\n                print(f\"[Hub Message to '{device_id}'] 답변 전송 완료\\n\")\n\n    except WebSocketDisconnect:"
  ],
  "brain": [
    "core/brain.py",
    848,
    "        recent_turns = memory.get_history(session_id)[-4:]\n        recent_ctx = \" \".join(str(t.get(\"text\", \"\"))[:180] for t in recent_turns)\n        skill_route = skill_router.route(user_message, recent_context=recent_ctx)\n        print(\n            f\"\\n[Track 1 SkillRouter] 장착 스킬: {skill_route.matched_skills or ['core_only']} \"\n            f\"| 활성 도구({len(skill_route.active_tools)}): {skill_route.active_tools}\"\n        )\n\n        contents = self._prepare_contents(user_message, session_id)\n        active_system_prompt = self._get_augmented_system_prompt(\n            skill_instructions=skill_route.skill_instructions + memory.thread_hint(session_id),\n            user_message=user_message,\n        )\n\n        ranked_models = self.health_manager.get_ranked_models()\n        print(f\"\\n[Dynamic Brain] 동적 모델 라인업: {ranked_models} (최우선: '{ranked_models[0]}')\")\n\n        # [Track 1] 다단계 ReAct 도구 루프 + 근거 장부 (core/agent_loop.py)\n        agent = AgentLoop(self._agent_loop_deps(session_id))\n        if self.client:"
  ],
  "model": [
    "core/brain.py",
    59,
    "    def record_failure(self, model: str, error_msg: str):\n        now = time.time()\n        # HTTP 상태 코드 404 정밀 감지 (문자열 내 우연한 404 숫자 오탐 방지)\n        if \"'code': 404\" in error_msg or '\"code\": 404' in error_msg or \"NOT_FOUND\" in error_msg:\n            self.cooldowns[model] = now + 86400\n            self.status_notes[model] = \"DEPRECATED (404)\"\n            print(f\"[ModelHealth] '{model}' 만료 감지 -> 24시간 비활성화\")\n        elif \"'code': 429\" in error_msg or '\"code\": 429' in error_msg or \"RESOURCE_EXHAUSTED\" in error_msg or \"429\" in error_msg:\n            # 429 쿼터 한도 초과는 60초간 일시 쿨다운\n            self.cooldowns[model] = now + 60\n            self.status_notes[model] = \"QUOTA_EXHAUSTED (429)\"\n            print(f\"[ModelHealth] '{model}' 429 쿼터 초과 -> 60초간 서킷 쿨다운\")\n        elif \"'code': 503\" in error_msg or '\"code\": 503' in error_msg or \"UNAVAILABLE\" in error_msg or \"503\" in error_msg:\n            # 503 서버 과부하는 30초간 우회 격리\n            self.cooldowns[model] = now + 30\n            self.status_notes[model] = \"SERVER_OVERLOAD (503)\"\n            print(f\"[ModelHealth] '{model}' 503 과부하 감지 -> 30초간 우회 쿨다운\")\n        else:\n            self.cooldowns[model] = now + 15\n            self.status_notes[model] = \"TEMPORARY_ERROR\"\n\n    def get_ranked_models(self) -> List[str]:\n        now = time.time()\n        # 1군: 쿨다운이 지난 건강한 모델군 (원래 우선순위 유지)\n        healthy = [m for m in self.base_models if self.cooldowns.get(m, 0) <= now]\n        # 2군: 아직 쿨다운 중인 모델군 (쿨다운 해제 임박 순)\n        in_cooldown = [m for m in self.base_models if self.cooldowns.get(m, 0) > now]\n        in_cooldown.sort(key=lambda m: self.cooldowns.get(m, 0))\n"
  ],
  "tier2-failover": [
    "core/brain.py",
    506,
    "        # Tier 2: 타사 클라우드 백업 (1순위 Groq -> 2순위 OpenRouter 순차 시도)\n        prev_tier = \"tier1_gemini\"\n        prev_model = t1_model\n        for provider in settings.get_tier2_providers():\n            tier2_attempted = True\n            p_name = provider[\"name\"]\n            p_model = provider[\"model\"]\n            last_t2_model = p_model\n            print(f\"[Emergency Brain - {p_name}] 예비 클라우드 '{p_model}' 전환 시도\")\n            ok, reply, tool_notices = await self._run_openai_tier_fallback(\n                tier_name=p_name,\n                base_url=provider[\"base_url\"],\n                api_key=provider[\"api_key\"],\n                model=p_model,\n                user_message=user_message,\n                session_id=session_id,\n                timeout=20.0,\n            )\n            llm_telemetry.record_failover(\n                from_tier=prev_tier, to_tier=\"tier2_cloud\",\n                from_model=prev_model, to_model=p_model,\n                reason=f\"{prev_tier} 응답 실패/과부하 -> {p_name} 전환\", stage=\"chat\", resolved=ok,\n            )\n            if ok:\n                notices.append(f\"*(구글 Gemini 연결 지연으로 예비 클라우드 {p_name}('{p_model}')로 전환했습니다.)*\\n\\n\")\n                notices.extend(tool_notices)\n                return True, reply, notices\n            prev_tier = \"tier2_cloud\"\n            prev_model = p_model\n"
  ],
  "monitor-data": [
    "server.py",
    260,
    "@app.get(\"/monitor/data\", dependencies=[Depends(verify_access_token)])\ndef llm_monitor_data(days: int = 14):\n    \"\"\"최근 N일간의 LLM 호출량, 토큰, 예상 API 비용, 평균 응답속도, 실시간 서킷 브레이커 및 Failover 이력을 반환합니다.\"\"\"\n    from core.llm_telemetry import llm_telemetry\n    from core.brain import model_health_manager\n\n    summary = llm_telemetry.get_dashboard_summary(days=days)\n    import os as _os\n    summary[\"billing_tier\"] = _os.getenv(\"GEMINI_BILLING_TIER\", \"free\").strip().lower()\n    t2_providers = settings.get_tier2_providers()\n    summary[\"live_health\"] = {\n        \"tier1_models\": model_health_manager.get_health_snapshot(),\n        \"tier2_configured\": bool(t2_providers),\n        \"tier2_model\": \" → \".join(f\"{p['name'].split()[-1]}:{p['model']}\" for p in t2_providers) if t2_providers else \"\",\n        \"tier2_providers\": [f\"{p['name']}: {p['model']}\" for p in t2_providers],\n        \"tier3_ollama_enabled\": bool(settings.OLLAMA_ENABLED),\n        \"tier3_model\": settings.OLLAMA_MODEL if settings.OLLAMA_ENABLED else \"\",\n    }"
  ],
  "node-response": [
    "core/node_rpc.py",
    54,
    "    def resolve_rpc_response(self, payload: Dict[str, Any]) -> bool:\n        \"\"\"노드로부터 도착한 rpc_response 패킷을 대기 중인 Future에 매칭합니다.\"\"\"\n        req_id = payload.get(\"request_id\")\n        if not req_id or req_id not in self._pending_calls:\n            return False\n        fut = self._pending_calls.pop(req_id, None)\n        if fut and not fut.done():\n            fut.set_result(payload)\n        return True"
  ],
  "node-send": [
    "core/node_rpc.py",
    75,
    "        req_id = f\"rpc-{uuid.uuid4().hex[:10]}\"\n        loop = asyncio.get_running_loop()\n        fut: asyncio.Future = loop.create_future()\n        self._pending_calls[req_id] = fut\n\n        packet = {\n            \"type\": \"rpc_request\",\n            \"request_id\": req_id,\n            \"action\": action,\n            \"params\": params or {},\n        }\n\n        sent = await self._sender(device_id, packet)"
  ],
  "skills-input": [
    "core/skill_router.py",
    590,
    "    def route(self, user_message: str, recent_context: str = \"\") -> SkillRouteResult:\n        msg = (user_message or \"\").strip().lower()\n        ctx = (recent_context or \"\").strip().lower()\n        selected_tools: List[str] = list(CORE_TOOLS)\n        seen_tools: Set[str] = set(CORE_TOOLS)\n        matched_skills: List[str] = []\n        instruction_blocks: List[str] = []"
  ],
  "skills-match": [
    "core/skill_router.py",
    610,
    "        for pack in self.packs:\n            matched_now = any(kw in msg for kw in pack.keywords)\n            matched_ctx = (\n                not matched_now\n                and pack.name in contextual_carryover\n                and bool(ctx)\n                and any(kw in ctx for kw in pack.keywords)\n            )\n            if matched_now or matched_ctx:\n                matched_skills.append(pack.name)\n                instruction_blocks.append(pack.instructions)\n                for t in pack.tools:\n                    if t not in seen_tools:\n                        seen_tools.add(t)\n                        selected_tools.append(t)\n\n        return SkillRouteResult(\n            active_tools=selected_tools,\n            matched_skills=matched_skills,\n            skill_instructions=\"\\n\\n\".join(instruction_blocks),\n        )"
  ],
  "discover": [
    "tools/registry.py",
    215,
    "                for attr_name in dir(module):\n                    attr = getattr(module, attr_name)\n                    if (\n                        inspect.isclass(attr)\n                        and issubclass(attr, BaseTool)\n                        and attr is not BaseTool\n                        and not inspect.isabstract(attr)\n                    ):\n                        tool_instance = attr()\n                        self.register(tool_instance)\n                        self._sync_dynamic_skill(tool_instance, module)"
  ],
  "execute": [
    "tools/registry.py",
    366,
    "        try:\n            print(f\"\\n[Tool Execution] 피루가 도구를 실행합니다: '{tool_name}' (인자: {redact_tool_args(tool_name, args)})\")\n            result = await tool.execute(**args)\n            ok = not (isinstance(result, dict) and str(result.get(\"status\", \"\")).lower() in (\"error\", \"failed\", \"fail\"))\n            return result\n        except Exception as e:\n            result = f\"도구 실행 중 오류가 발생했습니다: {str(e)}\"\n            return result\n        finally:\n            if not quiet:\n                from core.workflows.repair_feedback import observe_result"
  ],
  "clock": [
    "tools/plugins/datetime_tool.py",
    27,
    "    async def execute(self, **kwargs) -> Dict[str, str]:\n        now = datetime.now()\n        weekdays = [\"월요일\", \"화요일\", \"수요일\", \"목요일\", \"금요일\", \"토요일\", \"일요일\"]\n        weekday_str = weekdays[now.weekday()]\n        \n        return {\n            \"datetime\": now.strftime(\"%Y년 %m월 %d일 %H시 %M분 %S초\"),\n            \"date\": now.strftime(\"%Y-%m-%d\"),\n            \"time\": now.strftime(\"%H:%M:%S\"),\n            \"weekday\": weekday_str\n        }"
  ],
  "briefing": [
    "core/workflows/daily_briefing_flow.py",
    92,
    "        today_cal, tomorrow_cal, todos, weather, unread_emails, outing = await asyncio.gather(\n            self._safe_exec(\"google_calendar\", {\"action\": \"list\", \"time_range\": \"today\"}),\n            self._safe_exec(\"google_calendar\", {\"action\": \"list\", \"time_range\": \"tomorrow\"}),\n            self._safe_exec(\"todo_manager\", {\"action\": \"list\"}),\n            self._safe_exec(weather_tool_name, weather_args),\n            _safe_email_unread(),\n            _safe_outing_advice(),\n        )\n\n        now = datetime.now()\n        weekdays = [\"월\", \"화\", \"수\", \"목\", \"금\", \"토\", \"일\"]\n        return {\n            \"timestamp\": f\"{now.year}년 {now.month:02d}월 {now.day:02d}일 {weekdays[now.weekday()]}요일 {now.strftime('%H:%M')}\",\n            \"location\": location,\n            \"weather\": weather,\n            \"outing_advice\": outing,\n            \"today_calendar\": today_cal,\n            \"tomorrow_calendar\": tomorrow_cal,\n            \"todos\": todos,\n            \"unread_emails\": unread_emails,\n            \"galaxy_health\": health_store.get_latest() or \"동기화된 워치 건강 데이터 없음\",\n            \"phone_telemetry\": node_rpc.get_telemetry(\"android_phone\") or \"스마트폰 미연결\",\n        }"
  ],
  "gate-brain": [
    "core/agent_loop.py",
    708,
    "                # [안전 2단계] ① 접점 권한 검사 → ② 고위험·오염 후 변경은 확인 게이트 (piru-guide 'gate-brain' 발췌 시작점)\n                perm = self.deps.permission_check(session_id, name, args) or {}\n                if not perm.get(\"allowed\", False):\n                    msg = perm.get(\"block_message\") or \"이 접점에서는 허용되지 않는 작업입니다.\"\n                    ledger.add(name, args, \"blocked\", str(perm.get(\"reason\", \"권한 차단\")), mutating=mutating, untrusted=False)\n                    yield f\"{msg}\\n\\n\"\n                    response_parts.append(self._fn_response(name, {\"status\": \"blocked\", \"reason\": perm.get(\"reason\", \"\")}))\n                    continue\n\n                # 고위험 호출, 또는 비신뢰 데이터 유입 후의 변경 호출 → 확인 게이트에서 정지 (v1: 자동 재개 없음)\n                if self.deps.is_high_risk(name, args) or (tainted and mutating):\n                    if tainted and mutating:\n                        print(f\"[AgentLoop C5] 비신뢰 데이터 유입 후 변경 호출 '{name}' -> 확인 게이트\")\n                    prefix = ledger.executed_steps_text()\n                    gate = self.deps.stage_action(session_id, name, args)\n                    res.gated = True\n                    res.final_text = prefix + gate\n                    yield prefix + gate\n                    return\n\n                if name == \"life_codex\" and args.get(\"action\") == \"remember\":\n                    res.remembered_via_tool = True\n\n                yield f\"*({step}단계 · 도구 '{name}' 실행 중...)*\\n\\n\"\n                try:"
  ],
  "gate-confirm": [
    "core/workflows/safe_action_guard.py",
    274,
    "        pending = self.take_pending(session_id)\n        if not pending:\n            return False, \"\"\n        if pending.tool_name == \"script_runner\":\n            return await self._confirm_script(session_id, pending, user_message)\n\n        normalized = (user_message or \"\").strip().lower().rstrip(\".!?~\")\n        if normalized in CONFIRM_WORDS:\n            from core.permissions import permission_manager\n            from tools.registry import registry\n            perm = permission_manager.check(session_id, pending.tool_name, pending.tool_args)\n            if not perm[\"allowed\"]:\n                return True, perm[\"block_message\"]\n            if pending.tool_name == \"google_calendar\" and pending.tool_args.get(\"action\") == \"apply_title_edits\":\n                from asyncio import to_thread\n\n                tool = registry.tools.get(\"google_calendar\")\n                if not tool:\n                    return True, \"구글 캘린더 도구를 사용할 수 없습니다.\"\n                result = await to_thread(tool.apply_title_edits, pending.tool_args[\"edits\"])\n                from core.workflows.repair_feedback import observe_result\n                observe_result(\"google_calendar\", {\"action\": \"apply_title_edits\"}, result)\n                return True, result[\"message\"]\n            result = await registry.execute_tool(pending.tool_name, pending.tool_args)\n            msg = (result.get(\"message\") or result.get(\"summary\") or str(result)) if isinstance(result, dict) else str(result)\n            failed = (isinstance(result, dict) and str(result.get(\"status\", \"\")).lower() in (\"error\", \"failed\", \"fail\", \"blocked\")) or (isinstance(result, str) and result.startswith(\"도구 실행 중 오류가 발생했습니다\"))\n            header = f\"*(안전 게이트 승인 실행 실패 → '{pending.tool_name}')*\\n\\n요청하신 작업을 완료하지 못했습니다.\" if failed else f\"*(안전 게이트 승인 완료 → '{pending.tool_name}' 실행)*\\n\\n요청하신 작업을 완료했습니다.\"\n            return True, f\"{header}\\n{msg}\"\n\n        if normalized in CANCEL_WORDS:\n            return True, \"보류 중이던 작업을 안전하게 취소했습니다.\""
  ],
  "permissions-check": [
    "core/permissions.py",
    276,
    "    def check(\n        self,\n        session_id: str,\n        tool_name: str,\n        tool_args: Optional[Dict[str, Any]] = None,\n    ) -> Dict[str, Any]:\n        \"\"\"세션의 접점 권한으로 해당 도구 호출이 허용되는지 검사합니다.\"\"\"\n        surface, current_tier = self.get_session_tier(session_id)\n        risk = classify_tool_risk(tool_name, tool_args)\n        req_tier = required_tier_for_risk(risk)\n\n        # 정책 변경(permission_policy set_policy/reset)은 오직 pc_local에서만 허용.\n        # pc_local에서는 등급과 무관하게 항상 허용 → pc_local을 낮춰도 스스로 잠기지 않음\n        if tool_name == \"permission_policy\" and risk == \"high_risk\":\n            allowed = surface == \"pc_local\"\n            reason = \"\" if allowed else \"권한 정책 변경은 보안상 PC 로컬(pc_local)에서만 수행할 수 있습니다.\"\n        elif (tool_name or \"\").strip().lower() == \"script_runner\":\n            # 기능 스위치(PIRU_SCRIPT_RUNNER) + PC 로컬 + full 세 조건을 모두 만족해야 함.\n            # 모바일·원격을 full로 올려도 허용하지 않음 (등급 승격으로 우회 불가)\n            from core.script_gate import is_enabled\n            if not is_enabled():\n                allowed, reason = False, \"범용 스크립트 실행기는 꺼져 있습니다 (PIRU_SCRIPT_RUNNER=off).\"\n            elif surface != \"pc_local\" or current_tier != \"full\":\n                allowed, reason = False, \"범용 스크립트 실행은 PC 로컬(pc_local) 접점의 전체 권한(full)에서만 허용됩니다.\"\n            else:\n                allowed, reason = True, \"\"\n        else:\n            allowed = TIER_LEVELS.get(current_tier, 1) >= TIER_LEVELS.get(req_tier, 3)"
  ],
  "mcp-adapter": [
    "core/mcp_client.py",
    267,
    "class MCPToolAdapter(BaseTool):\n    \"\"\"외부 MCP 서버의 개별 도구를 피루 표준 BaseTool로 감싸는 어댑터\"\"\"\n\n    def __init__(\n        self,\n        server_name: str,\n        remote_tool_name: str,\n        description: str,\n        input_schema: Dict[str, Any],\n        connection: Any,\n    ):\n        super().__init__()\n        self._server_name = server_name\n        self._remote_name = remote_tool_name\n        self._local_name = sanitize_tool_identifier(server_name, remote_tool_name)\n        self._description = f\"[MCP:{server_name}] {description or remote_tool_name}\"\n        self._schema = sanitize_json_schema_for_gemini(input_schema)\n        self._conn = connection\n\n    @property\n    def name(self) -> str:\n        return self._local_name\n\n    @property\n    def description(self) -> str:\n        return self._description\n\n    @property\n    def parameters_schema(self) -> Dict[str, Any]:\n        return self._schema\n\n    async def execute(self, **kwargs) -> Dict[str, Any]:\n        try:\n            raw_res = await self._conn.call_tool(self._remote_name, kwargs)\n            return {\n                \"status\": \"error\" if raw_res.get(\"isError\") else \"success\",\n                \"mcp_server\": self._server_name,\n                \"mcp_tool\": self._remote_name,\n                \"content\": wrap_untrusted_mcp_result(self._server_name, self._remote_name, raw_res),\n            }\n        except Exception as e:\n            return {\n                \"status\": \"error\",\n                \"mcp_server\": self._server_name,\n                \"mcp_tool\": self._remote_name,\n                \"message\": f\"MCP 도구 실행 실패 ({self._server_name}/{self._remote_name}): {e}\",\n            }"
  ],
  "worker": [
    "core/subagents/manager.py",
    82,
    "        worker_cls = WORKER_CLASSES.get(worker_name)\n        if not worker_cls:\n            return SubAgentResult(worker_name, \"failed\", f\"알 수 없는 워커: {worker_name}\", 0.0)\n\n        if publish_start:\n            await event_bus.publish(\n                topic=\"subagent.started\",\n                source=worker_name,\n                payload={\"task\": task[:200]},\n                session_id=session_id,\n            )\n\n        worker = worker_cls()\n        try:\n            result = await worker.execute_lifecycle(task, llm_call)\n        finally:\n            # 작업 완료 즉시 인스턴스 참조 해제 (Ephemeral Teardown)\n            del worker\n\n        if notify_event_bus:\n            await event_bus.publish(\n                topic=\"subagent.completed\",\n                source=worker_name,\n                payload={\n                    \"status\": result.status,\n                    \"elapsed_sec\": result.elapsed_sec,\n                    \"summary\": result.summary[:1000],\n                },"
  ],
  "boot": [
    "tools/boot_shell.py",
    518,
    "    if os.name != \"nt\":\n        raise OSError(\"Windows 전용입니다.\")\n    escape = threading.Event()\n    key = secrets.token_urlsafe(24) if preview else settings.PIRU_ACCESS_TOKEN\n    listener = server = thread = None\n    if preview:\n        listener, server, thread = start_preview(key)\n    elif not _is_hub_port_open(settings.SERVER_PORT):\n        # 중앙 허브(server.py)는 백그라운드에서 병렬 워밍업하고, 초경량 셸 서버로 1초 내 즉시 화면 표시\n        start_hub()\n        listener, server, thread = start_fast_shell_server()\n    base = f\"http://127.0.0.1:{listener.getsockname()[1] if listener else settings.SERVER_PORT}\"\n    try:\n        with (nullcontext() if preview else GlobalEscape(escape)), httpx.Client(timeout=0.7, trust_env=False) as client:\n            def register():\n                return client.post(\n                    base + \"/boot-shell/action\", json={\"operation\": \"register\"},\n                    headers={\"X-Piru-Runner\": \"register\", **({\"Authorization\": f\"Bearer {key}\"} if key else {})},\n                )\n\n            try:"
  ],
  "intro": [
    "core/boot_shell_assets/intro.js",
    48,
    "  function setPhase(name) {\n    phase = name;\n    body.dataset.intro = name;\n    const choices = document.querySelector(\".choices\");\n    if (choices) choices.inert = name !== \"revealed\";\n  }"
  ],
  "rms": [
    "core/boot_shell_assets/shell.js",
    414,
    "function speechRms() {\n  if (!analyser || audioContext?.state !== \"running\") return 0;\n  analyser.getFloatTimeDomainData(samples);\n  let squares = 0;\n  for (const sample of samples) squares += sample * sample;\n  return Math.sqrt(squares / samples.length);\n}"
  ],
  "stt": [
    "voice/stt.py",
    164,
    "    def transcribe(self, audio_16k: np.ndarray) -> str:\n        \"\"\"1순위 Gemini Native Audio STT -> 실패/오프라인 시 2순위 로컬 faster-whisper 자동 폴백\"\"\"\n        sig = np.asarray(audio_16k, dtype=np.float32).flatten()\n        if sig.size < 4000:\n            return \"\"\n\n        # 1순위: Gemini 멀티모달 네이티브 음성 인식\n        gemini_text = self._transcribe_gemini(sig)\n        if gemini_text is not None:\n            return gemini_text\n\n        # 2순위: 오프라인 로컬 Whisper 백업\n        print(\"[PiruSTT] Gemini 오디오 전사 불가 -> 오프라인 로컬 Whisper 폴백 전환\")\n        return self._transcribe_whisper_offline(sig)\n"
  ],
  "cache": [
    "core/boot_shell_ui.py",
    379,
    "        text = greeting_text()\n        wav_cache = greeting_cache.with_suffix(\".wav.cache\")\n        gemini_profile = (DEFAULT_GEMINI_TTS_MODEL, GREETING_GEMINI_VOICE, DEFAULT_GEMINI_TTS_STYLE, text)\n        gemini_key = _greeting_key(\"gemini-boot-v2\", *gemini_profile)\n        # 이전 버전의 WAV도 동일 모델·음성·스타일·문구일 때만 재사용합니다.\n        legacy_gemini_key = _greeting_key(\"gemini\", *gemini_profile)\n        gemini_headers = {**NO_STORE, \"X-Piru-Greeting-Voice\": GREETING_GEMINI_VOICE}\n        edge_headers = {**NO_STORE, \"X-Piru-Greeting-Voice\": GREETING_VOICE}\n        async def split_headers(audio: bytes) -> dict:\n            split = await asyncio.to_thread(greeting_split_ms, audio, text)\n            return {\"X-Piru-Greeting-Split\": str(split)} if split else {}\n\n        cached_wav = await asyncio.to_thread(_read_greeting, wav_cache, gemini_key, legacy_gemini_key)\n        if cached_wav is not None:\n            audio, _ = cached_wav\n            if audio.startswith(b\"RIFF\") and audio[8:12] == b\"WAVE\":\n                return Response(audio, media_type=\"audio/wav\", headers={\n                    **gemini_headers, **await split_headers(audio), \"X-Piru-Greeting-Source\": \"gemini-cache\"})"
  ],
  "tts": [
    "core/boot_shell_ui.py",
    398,
    "        with tempfile.TemporaryDirectory(prefix=\"piru-greeting-\") as directory:\n            wav = Path(directory) / \"greeting.wav\"\n            voice = PiruTTS(follow_mode=False, gemini_model=DEFAULT_GEMINI_TTS_MODEL,\n                            gemini_voice=GREETING_GEMINI_VOICE, gemini_style=DEFAULT_GEMINI_TTS_STYLE)\n            audio = b\"\"\n            try:\n                if await voice.synthesize_gemini_wav(text, wav, timeout=16):\n                    audio = await asyncio.to_thread(wav.read_bytes)\n            except OSError:\n                pass\n            if audio.startswith(b\"RIFF\") and audio[8:12] == b\"WAVE\":\n                await asyncio.to_thread(_write_greeting, wav_cache, gemini_key, audio, \"[]\")\n                return Response(audio, media_type=\"audio/wav\", headers={\n                    **gemini_headers, **await split_headers(audio), \"X-Piru-Greeting-Source\": \"gemini-live\"})\n\n            key = _greeting_key(\"edge\", GREETING_VOICE, GREETING_RATE, GREETING_PITCH, text)\n            cached = await asyncio.to_thread(_read_greeting, greeting_cache, key)\n            if cached is not None:\n                audio, marks = cached\n                return Response(audio, media_type=\"audio/mpeg\", headers={**edge_headers, \"X-Piru-Greeting-Source\": \"edge-cache\", \"X-Piru-Speech-Marks\": marks})\n"
  ],
  "tts-sdk": [
    "voice/tts.py",
    385,
    "            contents=prompt,\n            config=types.GenerateContentConfig(\n                response_modalities=[\"AUDIO\"],\n                speech_config=types.SpeechConfig(\n                    voice_config=types.VoiceConfig(\n                        prebuilt_voice_config=types.PrebuiltVoiceConfig(\n                            voice_name=self.gemini_voice\n                        )\n                    )\n                ),\n            ),\n        )\n        audio_data = None\n        mime = \"\"\n        for cand in (resp.candidates or []):\n            for part in (cand.content.parts or []):\n                if getattr(part, \"inline_data\", None) and part.inline_data.data:\n                    audio_data = part.inline_data.data\n                    mime = part.inline_data.mime_type or \"\"\n                    break\n            if audio_data:\n                break\n        if not audio_data:\n            return False\n\n        output_path.parent.mkdir(parents=True, exist_ok=True)\n        if \"wav\" in mime.lower():\n            output_path.write_bytes(audio_data)\n        else:\n            self._write_pcm_wav(audio_data, output_path, sample_rate=24000)\n        return output_path.exists() and output_path.stat().st_size > 0"
  ],
  "tts-cooldown": [
    "voice/tts.py",
    417,
    "    async def synthesize_gemini_wav(self, text: str, output_path: Path, *, timeout: float = 15.0) -> bool:\n        \"\"\"Gemini 2.5 Native TTS(기본 Kore 중음)로 자연스러운 24kHz WAV 파일을 생성합니다.\"\"\"\n        global _gemini_tts_cooldown_until\n        if time.monotonic() < _gemini_tts_cooldown_until:\n            return False\n        try:\n            return await asyncio.wait_for(\n                asyncio.to_thread(self._synthesize_gemini_sync, text, output_path),\n                timeout=timeout,\n            )\n        except Exception as e:\n            err = str(e)\n            if \"429\" in err or \"RESOURCE_EXHAUSTED\" in err:\n                _gemini_tts_cooldown_until = time.monotonic() + GEMINI_TTS_429_COOLDOWN_SEC\n                print(\"[PiruTTS Fallback] Gemini TTS 일일/분당 한도 초과(429) -> 5분간 불필요한 재시도 생략 후 Edge-TTS 전환\")"
  ],
  "gpu-guard": [
    "core/tts_gpu_guard.py",
    385,
    "    def _detect_heavy_reason(self, snap: GPUSnapshot) -> tuple[str, bool]:\n        \"\"\"(무거운 작업 사유, 즉시 중단 필요 여부)를 반환합니다.\"\"\"\n        if snap.heavy_processes:\n            return f\"무거운 앱 감지 ({', '.join(snap.heavy_processes[:3])})\", True\n        if snap.other_cuda_mb >= self.other_cuda_pause_mb:\n            apps = \", \".join(snap.other_cuda_apps[:2]) or \"외부 CUDA 앱\"\n            return f\"외부 GPU 연산 감지 ({apps}, {snap.other_cuda_mb}MB)\", True\n        if snap.free_mb <= self.urgent_free_mb:\n            return f\"GPU 여유 VRAM 부족 ({snap.free_mb}MB 남음)\", True\n        if snap.free_mb <= self.pause_free_mb:\n            return f\"GPU 여유 VRAM 저하 ({snap.free_mb}MB 남음)\", False\n        return \"\", False\n"
  ],
  "gpu-yield": [
    "core/tts_gpu_guard.py",
    430,
    "        # Case 1: Qwen3 서버가 켜져 있을 때 -> 무거운 작업 감지 시 자동 양보\n        if online:\n            self._startup_attempted = True\n            self._free_since = None\n            if heavy_reason:\n                self._busy_streak += 1\n                if urgent or self._busy_streak >= 2:\n                    if self._last_action == \"stop_failed\" and t - self._last_action_at < 30:\n                        return \"stop_failed\"\n                    if low_ram and self._is_synthesizing():\n                        self._last_action = \"waiting_for_speech\"\n                        return \"waiting_for_speech\"\n                    if not self._do_stop():\n                        self._last_action = \"stop_failed\"\n                        self._last_action_at = t\n                        return \"stop_failed\"\n                    self.auto_paused = True\n                    self.paused_reason = heavy_reason\n                    self._busy_streak = 0\n                    self._last_action = \"auto_pause\""
  ],
  "memory": [
    "core/memory.py",
    44,
    "    def save(self):\n        \"\"\"원자적 저장(.tmp -> replace)으로 동시 쓰기·강제 종료 시 JSON 손실을 방지합니다.\"\"\"\n        with _mem_lock:\n            try:\n                tmp = MEMORY_FILE.with_suffix(\".json.tmp\")\n                with open(tmp, \"w\", encoding=\"utf-8\") as f:\n                    json.dump(self.data, f, ensure_ascii=False, indent=2)\n                tmp.replace(MEMORY_FILE)\n            except Exception as e:\n                print(f\"[MemoryManager Error] 메모리 저장 실패: {e}\")"
  ],
  "archive-schema": [
    "core/conversation_archive.py",
    97,
    "                CREATE TABLE IF NOT EXISTS threads (\n                    id TEXT PRIMARY KEY,\n                    title TEXT NOT NULL,\n                    topic TEXT NOT NULL DEFAULT 'etc',\n                    created_ts REAL NOT NULL,\n                    updated_ts REAL NOT NULL,\n                    archived INTEGER NOT NULL DEFAULT 0,\n                    auto_title INTEGER NOT NULL DEFAULT 1,\n                    context_from INTEGER NOT NULL DEFAULT 0\n                );\n                CREATE TABLE IF NOT EXISTS messages (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    thread_id TEXT NOT NULL,\n                    role TEXT NOT NULL,\n                    text TEXT NOT NULL,\n                    device TEXT NOT NULL DEFAULT '',\n                    ts REAL NOT NULL\n                );\n                CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, id);"
  ],
  "archive-save": [
    "core/conversation_archive.py",
    206,
    "    def add_message(self, thread_id: str, role: str, text: str, device: str = \"\", ts: Optional[float] = None) -> int:\n        th = self.get_thread(thread_id)\n        if not th:\n            thread_id, th = MAIN_THREAD_ID, self.get_thread(MAIN_THREAD_ID)\n        now = ts or time.time()\n        body = (text or \"\")[:MAX_MESSAGE_CHARS]\n        with self._lock:\n            cur = self._conn.execute(\n                \"INSERT INTO messages(thread_id, role, text, device, ts) VALUES (?,?,?,?,?)\",\n                (thread_id, role, body, device or \"\", now),\n            )\n            if th[\"auto_title\"] and role == \"user\" and body.strip():\n                self._conn.execute(\"UPDATE threads SET title=?, auto_title=0, updated_ts=? WHERE id=?\", (auto_title_from(body), now, thread_id))\n            else:\n                self._conn.execute(\"UPDATE threads SET updated_ts=? WHERE id=?\", (now, thread_id))\n            self._conn.commit()\n            return int(cur.lastrowid)"
  ],
  "archive-context": [
    "core/memory.py",
    146,
    "    def append_turn(self, session_id: str, role: str, text: str, max_turns: int = 20):\n        bucket = self._resolve_bucket(session_id)\n        if bucket.startswith(\"thread:\"):\n            tid = bucket[7:]\n            try:\n                self.archive.add_message(tid, role, text, session_id)\n                window = self.archive.recent_context(tid, limit=max_turns + 1)\n                if len(window) > max_turns:  # 맥락 창에서 밀려난 턴은 장기 일화 기억으로 요약 대기\n                    from core.episodic_memory import episodic_memory\n                    episodic_memory.enqueue_turns(window[:1])\n            except Exception as e:\n                print(f\"[MemoryManager Warning] 스레드 대화 저장 실패: {e}\")\n            if role == \"user\":\n                self.last_activity_ts = time.time()\n            return"
  ],
  "archive-browser": [
    "server.py",
    1206,
    "            async function loadThreadMessages(threadId, focusMid) {\n                try {\n                    let data = await api(\"/threads/\" + threadId + \"/messages?limit=300\");\n                    if (focusMid && !data.messages.some((m) => m.id === focusMid)) data = await api(\"/threads/\" + threadId + \"/messages?limit=2000\");\n                    if (threadId !== activeThreadId) return;\n                    chatBox.innerHTML = \"\";\n                    const ctxFrom = (data.thread && data.thread.context_from) || 0;\n                    let dividerShown = false;\n                    for (const m of data.messages) {"
  ],
  "archive-route": [
    "server.py",
    2076,
    "@app.get(\"/threads/{thread_id}/messages\", dependencies=[Depends(verify_access_token)])\ndef thread_messages(thread_id: str, limit: int = 300, before_id: int = 0):\n    th = _thread_or_404(thread_id)\n    return {\"thread\": th, \"messages\": memory.archive.get_messages(thread_id, limit=limit, before_id=before_id or None)}"
  ],
  "archive-read": [
    "core/conversation_archive.py",
    241,
    "    def get_messages(self, thread_id: str, limit: int = 300, before_id: Optional[int] = None) -> List[Dict[str, Any]]:\n        sql = \"SELECT id, role, text, device, ts FROM messages WHERE thread_id=?\"\n        args: List[Any] = [thread_id]\n        if before_id:\n            sql += \" AND id<?\"\n            args.append(int(before_id))\n        sql += \" ORDER BY id DESC LIMIT ?\"\n        args.append(max(1, min(int(limit), 2000)))\n        with self._lock:\n            rows = self._conn.execute(sql, args).fetchall()\n        return [dict(r) for r in reversed(rows)]"
  ],
  "config": [
    "core/config.py",
    10,
    "# 프로젝트 루트 디렉터리 경로 (.env 파일 위치)\nBASE_DIR = Path(__file__).resolve().parent.parent\n\n# .env 파일 로드 — .env가 항상 우선합니다.\n# 제어 센터·부팅 셸처럼 오래 떠 있는 부모 프로세스가 허브를 다시 띄우면, 부모가 예전에 읽은 .env 값\n# (예: 토큰을 넣기 전의 빈 PIRU_ACCESS_TOKEN)이 환경 변수로 상속됩니다. override=False면 그 낡은 값이\n# 새 .env를 가려 토큰을 넣어도 127.0.0.1에만 바인딩되는 문제가 생기므로 override=True로 다시 읽습니다.\nload_dotenv(BASE_DIR / \".env\", override=True)\n\nclass Settings:\n    # 비서 및 사용자 기본 정보 (개인정보 보호를 위해 실제 이름/호칭은 .env에서만 설정)\n    BOT_NAME: str = os.getenv(\"BOT_NAME\", \"피루 (Piru)\")\n    USER_NAME: str = os.getenv(\"USER_NAME\", \"사용자\").strip() or \"사용자\""
  ],
  "token": [
    "server.py",
    56,
    "def verify_access_token(request: Request) -> None:\n    \"\"\"경로별 2차 방어: HubAuthMiddleware와 같은 규칙(core/hub_auth.py)으로 다시 검증합니다.\n    로컬(loopback + 로컬 Origin)은 토큰 없이 허용, 원격은 Bearer 헤더 또는 ?token= 쿼리가 필요합니다.\"\"\"\n    decision = evaluate_access(\n        peer_host=request.client.host if request.client else \"\",\n        headers=lower_headers(request.headers.raw),\n        path=request.url.path,\n        query_string=request.url.query,\n        expected_token=settings.PIRU_ACCESS_TOKEN,\n        server_port=settings.SERVER_PORT,\n    )\n    if decision is not None:\n        status, reason = decision\n        raise HTTPException(\n            status_code=status, detail=reason,\n            headers={\"WWW-Authenticate\": \"Bearer\"} if status == 401 else None,\n        )"
  ],
  "test": [
    "tests/test_boot_shell.py",
    28,
    "def load_tests(loader, suite, pattern):\n    # 일반 unittest 실행도 프로젝트의 data/ 대신 복제한 임시 루트를 사용합니다.\n    if os.environ.get(\"PIRU_BOOT_TEST_ROOT\") == str(PROJECT) and not (PROJECT / \".env\").exists():\n        return suite\n\n    def isolated():\n        with tempfile.TemporaryDirectory(prefix=\"piru-boot-tests-\") as directory:\n            root = Path(directory)\n            for name in (\"core\", \"tools\", \"voice\", \"tests\"):\n                shutil.copytree(PROJECT / name, root / name, ignore=shutil.ignore_patterns(\"__pycache__\"))\n            for name in (\"server.py\", \"setup_boot_shell.py\"):\n                shutil.copy2(PROJECT / name, root / name)\n            env = {**os.environ, \"PIRU_BOOT_TEST_ROOT\": str(root), \"PYTHONUTF8\": \"1\", \"GEMINI_API_KEY\": \"\"}\n            env.pop(\"PYTHONPATH\", None)\n            result = subprocess.run(\n                [sys.executable, \"-m\", \"unittest\", \"discover\", \"-s\", \"tests\", \"-p\", \"test_boot_shell.py\", \"-v\"],\n                cwd=root, env=env, capture_output=True, encoding=\"utf-8\", timeout=90,\n            )\n            if result.returncode:\n                raise AssertionError(result.stdout + result.stderr)"
  ]
};
