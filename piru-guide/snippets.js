// 2026-12-06 source snapshot. Line numbers refer to the source files.
const snippets = {
  "mount": [
    "server.py",
    39,
    "    allow_headers=[\"Authorization\", \"Content-Type\"],\n)\napp.include_router(create_boot_shell_router(guard=SafeActionGuard()))\n\nbrain = PiruBrain()"
  ],
  "chat": [
    "server.py",
    2197,
    "@app.post(\"/chat\", dependencies=[Depends(verify_access_token)])\nasync def chat_endpoint(req: ChatRequest, request: Request):\n    from core.permissions import permission_manager, resolve_client_host\n    client_host = resolve_client_host(request.client.host if request.client else \"\", request.headers)\n    permission_manager.register_session(req.session_id, client_host=client_host)\n    if req.target_device and req.target_device in manager.active_connections and req.target_device != req.session_id:\n        await manager.send_to_device(req.target_device, {\n            \"type\": \"device_command\",\n            \"from_device\": req.session_id,\n            \"message\": req.message,\n        })\n    reply = await brain.think_and_reply(req.message, session_id=req.session_id)\n    return {\"reply\": reply, \"target_device\": req.target_device or req.session_id}"
  ],
  "collect": [
    "core/brain.py",
    1210,
    "    async def think_and_reply(self, user_message: str, session_id: str = \"default\") -> str:\n        full_reply = \"\"\n        async for chunk in self.think_and_reply_stream(user_message, session_id=session_id):\n            full_reply += chunk\n        return full_reply"
  ],
  "stream": [
    "server.py",
    2294,
    "            if user_msg:\n                print(f\"\\n[Hub Message from '{device_id}'] > {user_msg}\")\n                _register_ws_surface()\n                # 피루 실시간 스트리밍 답변 생성\n                async for chunk in brain.think_and_reply_stream(user_msg, session_id=device_id):\n                    await websocket.send_json({\n                        \"type\": \"stream_chunk\",\n                        \"chunk\": chunk\n                    })\n                await websocket.send_json({\"type\": \"stream_end\"})\n                print(f\"[Hub Message to '{device_id}'] 답변 전송 완료\\n\")\n\n    except WebSocketDisconnect:\n        manager.disconnect(device_id)"
  ],
  "brain": [
    "core/brain.py",
    767,
    "        recent_turns = memory.get_history(session_id)[-4:]\n        recent_ctx = \" \".join(str(t.get(\"text\", \"\"))[:180] for t in recent_turns)\n        skill_route = skill_router.route(user_message, recent_context=recent_ctx)\n        print(\n            f\"\\n[Track 1 SkillRouter] 장착 스킬: {skill_route.matched_skills or ['core_only']} \"\n            f\"| 활성 도구({len(skill_route.active_tools)}): {skill_route.active_tools}\"\n        )\n\n        contents = self._prepare_contents(user_message, session_id)\n        gemini_tools = registry.get_gemini_tools(allowed_names=skill_route.active_tools)\n        active_system_prompt = self._get_augmented_system_prompt(\n            skill_instructions=skill_route.skill_instructions + memory.thread_hint(session_id),\n            user_message=user_message,\n        )\n\n        config = types.GenerateContentConfig(\n            system_instruction=active_system_prompt,\n            temperature=modes.mode_manager.temperature(0.7),\n            tools=gemini_tools if gemini_tools else None\n        )"
  ],
  "model": [
    "core/brain.py",
    50,
    "    def record_failure(self, model: str, error_msg: str):\n        now = time.time()\n        # HTTP 상태 코드 404 정밀 감지 (문자열 내 우연한 404 숫자 오탐 방지)\n        if \"'code': 404\" in error_msg or '\"code\": 404' in error_msg or \"NOT_FOUND\" in error_msg:\n            self.cooldowns[model] = now + 86400\n            self.status_notes[model] = \"DEPRECATED (404)\"\n            print(f\"[ModelHealth] '{model}' 만료 감지 -> 24시간 비활성화\")\n        elif \"'code': 429\" in error_msg or '\"code\": 429' in error_msg or \"RESOURCE_EXHAUSTED\" in error_msg or \"429\" in error_msg:\n            # 429 쿼터 한도 초과는 60초간 일시 쿨다운\n            self.cooldowns[model] = now + 60\n            self.status_notes[model] = \"QUOTA_EXHAUSTED (429)\"\n            print(f\"[ModelHealth] '{model}' 429 쿼터 초과 -> 60초간 서킷 쿨다운\")\n        elif \"'code': 503\" in error_msg or '\"code\": 503' in error_msg or \"UNAVAILABLE\" in error_msg or \"503\" in error_msg:\n            # 503 서버 과부하는 30초간 우회 격리\n            self.cooldowns[model] = now + 30\n            self.status_notes[model] = \"SERVER_OVERLOAD (503)\"\n            print(f\"[ModelHealth] '{model}' 503 과부하 감지 -> 30초간 우회 쿨다운\")\n        else:\n            self.cooldowns[model] = now + 15\n            self.status_notes[model] = \"TEMPORARY_ERROR\"\n\n    def get_ranked_models(self) -> List[str]:\n        now = time.time()\n        # 1군: 쿨다운이 지난 건강한 모델군 (원래 우선순위 유지)\n        healthy = [m for m in self.base_models if self.cooldowns.get(m, 0) <= now]\n        # 2군: 아직 쿨다운 중인 모델군 (쿨다운 해제 임박 순)\n        in_cooldown = [m for m in self.base_models if self.cooldowns.get(m, 0) > now]\n        in_cooldown.sort(key=lambda m: self.cooldowns.get(m, 0))\n\n        ranked = healthy + in_cooldown\n        return ranked"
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
    186,
    "                for attr_name in dir(module):\n                    attr = getattr(module, attr_name)\n                    if (\n                        inspect.isclass(attr)\n                        and issubclass(attr, BaseTool)\n                        and attr is not BaseTool\n                        and not inspect.isabstract(attr)\n                    ):\n                        tool_instance = attr()\n                        self.register(tool_instance)\n                        self._sync_dynamic_skill(tool_instance, module)"
  ],
  "execute": [
    "tools/registry.py",
    336,
    "        try:\n            print(f\"\\n[Tool Execution] 피루가 도구를 실행합니다: '{tool_name}' (인자: {args})\")\n            result = await tool.execute(**args)\n            ok = not (isinstance(result, dict) and str(result.get(\"status\", \"\")).lower() in (\"error\", \"failed\", \"fail\"))\n            return result\n        except Exception as e:\n            return f\"도구 실행 중 오류가 발생했습니다: {str(e)}\"\n        finally:\n            if presence is not None:\n                try:\n                    presence.end(token, ok=ok)"
  ],
  "briefing": [
    "core/workflows/daily_briefing_flow.py",
    92,
    "        today_cal, tomorrow_cal, todos, weather, unread_emails, outing = await asyncio.gather(\n            self._safe_exec(\"google_calendar\", {\"action\": \"list\", \"time_range\": \"today\"}),\n            self._safe_exec(\"google_calendar\", {\"action\": \"list\", \"time_range\": \"tomorrow\"}),\n            self._safe_exec(\"todo_manager\", {\"action\": \"list\"}),\n            self._safe_exec(weather_tool_name, weather_args),\n            _safe_email_unread(),\n            _safe_outing_advice(),\n        )\n\n        now = datetime.now()\n        weekdays = [\"월\", \"화\", \"수\", \"목\", \"금\", \"토\", \"일\"]\n        return {\n            \"timestamp\": f\"{now.year}년 {now.month:02d}월 {now.day:02d}일 {weekdays[now.weekday()]}요일 {now.strftime('%H:%M')}\",\n            \"location\": location,\n            \"weather\": weather,\n            \"outing_advice\": outing,\n            \"today_calendar\": today_cal,\n            \"tomorrow_calendar\": tomorrow_cal,\n            \"todos\": todos,\n            \"unread_emails\": unread_emails,\n            \"galaxy_health\": health_store.get_latest() or \"동기화된 워치 건강 데이터 없음\",\n            \"phone_telemetry\": node_rpc.get_telemetry(\"android_phone\") or \"스마트폰 미연결\",\n        }"
  ],
  "gate-brain": [
    "core/brain.py",
    900,
    "            perm = permission_manager.check(session_id, tool_name, tool_args)\n            if not perm[\"allowed\"]:\n                yield perm[\"block_message\"]\n                memory.append_turn(session_id, \"user\", user_message)\n                memory.append_turn(session_id, \"model\", perm[\"block_message\"])\n                return\n\n            # [Track 2 안전 확인 게이트] 외부 영향/고위험 동작은 실행 전 사용자의 승인 요청\n            if safe_action_guard.is_high_risk(tool_name, tool_args):\n                gate_prompt = safe_action_guard.stage_action(session_id, tool_name, tool_args)\n                yield gate_prompt\n                # 주의: 게이트 원문을 memory에 저장하지 않아 다음 턴에 LLM이 게이트를 말로 흉내 내며 도구 호출을 생략하는 버그 원천 차단\n                return\n\n            yield f\"*(도구 '{tool_name}' 실행 중...)*\\n\\n\"\n            tool_result = await registry.execute_tool(tool_name, tool_args)"
  ],
  "gate-confirm": [
    "core/workflows/safe_action_guard.py",
    196,
    "        pending = self.take_pending(session_id)\n        if not pending:\n            return False, \"\"\n\n        normalized = (user_message or \"\").strip().lower().rstrip(\".!?~\")\n        if normalized in CONFIRM_WORDS:\n            from tools.registry import registry\n\n            result = await registry.execute_tool(pending.tool_name, pending.tool_args)\n            if isinstance(result, dict):\n                msg = result.get(\"message\") or result.get(\"summary\") or str(result)\n            else:\n                msg = str(result)\n            return True, f\"*(안전 게이트 승인 완료 → '{pending.tool_name}' 실행)*\\n\\n요청하신 작업을 완료했습니다.\\n{msg}\"\n\n        if normalized in CANCEL_WORDS:\n            return True, \"보류 중이던 작업을 안전하게 취소했습니다.\""
  ],
  "worker": [
    "core/subagents/manager.py",
    80,
    "        worker_cls = WORKER_CLASSES.get(worker_name)\n        if not worker_cls:\n            return SubAgentResult(worker_name, \"failed\", f\"알 수 없는 워커: {worker_name}\", 0.0)\n\n        await event_bus.publish(\n            topic=\"subagent.started\",\n            source=worker_name,\n            payload={\"task\": task[:200]},\n            session_id=session_id,\n        )\n\n        worker = worker_cls()\n        try:\n            result = await worker.execute_lifecycle(task, llm_call)\n        finally:\n            # 작업 완료 즉시 인스턴스 참조 해제 (Ephemeral Teardown)\n            del worker\n\n        if notify_event_bus:\n            await event_bus.publish(\n                topic=\"subagent.completed\",\n                source=worker_name,\n                payload={\n                    \"status\": result.status,\n                    \"elapsed_sec\": result.elapsed_sec,\n                    \"summary\": result.summary[:1000],\n                },\n                session_id=session_id,\n            )\n        return result"
  ],
  "boot": [
    "tools/boot_shell.py",
    518,
    "    if os.name != \"nt\":\n        raise OSError(\"Windows 전용입니다.\")\n    escape = threading.Event()\n    key = secrets.token_urlsafe(24) if preview else settings.PIRU_ACCESS_TOKEN\n    listener = server = thread = None\n    if preview:\n        listener, server, thread = start_preview(key)\n    elif not _is_hub_port_open(settings.SERVER_PORT):\n        # 중앙 허브(server.py)는 백그라운드에서 병렬 워밍업하고, 초경량 셸 서버로 1초 내 즉시 화면 표시\n        start_hub()\n        listener, server, thread = start_fast_shell_server()\n    base = f\"http://127.0.0.1:{listener.getsockname()[1] if listener else settings.SERVER_PORT}\"\n    try:\n        with (nullcontext() if preview else GlobalEscape(escape)), httpx.Client(timeout=0.7, trust_env=False) as client:\n            def register():\n                return client.post(\n                    base + \"/boot-shell/action\", json={\"operation\": \"register\"},\n                    headers={\"X-Piru-Runner\": \"register\", **({\"Authorization\": f\"Bearer {key}\"} if key else {})},\n                )"
  ],
  "intro": [
    "core/boot_shell_assets/intro.js",
    42,
    "  function setPhase(name) {\n    phase = name;\n    body.dataset.intro = name;\n    const choices = document.querySelector(\".choices\");\n    if (choices) choices.inert = name !== \"revealed\";\n  }"
  ],
  "rms": [
    "core/boot_shell_assets/shell.js",
    403,
    "function speechRms() {\n  if (!analyser || audioContext?.state !== \"running\") return 0;\n  analyser.getFloatTimeDomainData(samples);\n  let squares = 0;\n  for (const sample of samples) squares += sample * sample;\n  return Math.sqrt(squares / samples.length);\n}"
  ],
  "stt": [
    "voice/stt.py",
    164,
    "    def transcribe(self, audio_16k: np.ndarray) -> str:\n        \"\"\"1순위 Gemini Native Audio STT -> 실패/오프라인 시 2순위 로컬 faster-whisper 자동 폴백\"\"\"\n        sig = np.asarray(audio_16k, dtype=np.float32).flatten()\n        if sig.size < 4000:\n            return \"\"\n\n        # 1순위: Gemini 멀티모달 네이티브 음성 인식\n        gemini_text = self._transcribe_gemini(sig)\n        if gemini_text is not None:\n            return gemini_text\n\n        # 2순위: 오프라인 로컬 Whisper 백업\n        print(\"[PiruSTT] Gemini 오디오 전사 불가 -> 오프라인 로컬 Whisper 폴백 전환\")\n        return self._transcribe_whisper_offline(sig)"
  ],
  "cache": [
    "core/boot_shell_ui.py",
    362,
    "        text = greeting_text()\n        wav_cache = greeting_cache.with_suffix(\".wav.cache\")\n        gemini_profile = (DEFAULT_GEMINI_TTS_MODEL, GREETING_GEMINI_VOICE, DEFAULT_GEMINI_TTS_STYLE, text)\n        gemini_key = _greeting_key(\"gemini-boot-v2\", *gemini_profile)\n        # 이전 버전의 WAV도 동일 모델·음성·스타일·문구일 때만 재사용합니다.\n        legacy_gemini_key = _greeting_key(\"gemini\", *gemini_profile)\n        gemini_headers = {**NO_STORE, \"X-Piru-Greeting-Voice\": GREETING_GEMINI_VOICE}\n        edge_headers = {**NO_STORE, \"X-Piru-Greeting-Voice\": GREETING_VOICE}\n        async def split_headers(audio: bytes) -> dict:\n            split = await asyncio.to_thread(greeting_split_ms, audio, text)\n            return {\"X-Piru-Greeting-Split\": str(split)} if split else {}\n\n        cached_wav = await asyncio.to_thread(_read_greeting, wav_cache, gemini_key, legacy_gemini_key)\n        if cached_wav is not None:\n            audio, _ = cached_wav\n            if audio.startswith(b\"RIFF\") and audio[8:12] == b\"WAVE\":\n                return Response(audio, media_type=\"audio/wav\", headers={\n                    **gemini_headers, **await split_headers(audio), \"X-Piru-Greeting-Source\": \"gemini-cache\"})"
  ],
  "tts": [
    "core/boot_shell_ui.py",
    381,
    "        with tempfile.TemporaryDirectory(prefix=\"piru-greeting-\") as directory:\n            wav = Path(directory) / \"greeting.wav\"\n            voice = PiruTTS(follow_mode=False, gemini_model=DEFAULT_GEMINI_TTS_MODEL,\n                            gemini_voice=GREETING_GEMINI_VOICE, gemini_style=DEFAULT_GEMINI_TTS_STYLE)\n            audio = b\"\"\n            try:\n                if await voice.synthesize_gemini_wav(text, wav, timeout=16):\n                    audio = await asyncio.to_thread(wav.read_bytes)\n            except OSError:\n                pass\n            if audio.startswith(b\"RIFF\") and audio[8:12] == b\"WAVE\":\n                await asyncio.to_thread(_write_greeting, wav_cache, gemini_key, audio, \"[]\")\n                return Response(audio, media_type=\"audio/wav\", headers={\n                    **gemini_headers, **await split_headers(audio), \"X-Piru-Greeting-Source\": \"gemini-live\"})\n\n            key = _greeting_key(\"edge\", GREETING_VOICE, GREETING_RATE, GREETING_PITCH, text)\n            cached = await asyncio.to_thread(_read_greeting, greeting_cache, key)\n            if cached is not None:\n                audio, marks = cached\n                return Response(audio, media_type=\"audio/mpeg\", headers={**edge_headers, \"X-Piru-Greeting-Source\": \"edge-cache\", \"X-Piru-Speech-Marks\": marks})"
  ],
  "memory": [
    "core/memory.py",
    44,
    "    def save(self):\n        \"\"\"원자적 저장(.tmp -> replace)으로 동시 쓰기·강제 종료 시 JSON 손실을 방지합니다.\"\"\"\n        with _mem_lock:\n            try:\n                tmp = MEMORY_FILE.with_suffix(\".json.tmp\")\n                with open(tmp, \"w\", encoding=\"utf-8\") as f:\n                    json.dump(self.data, f, ensure_ascii=False, indent=2)\n                tmp.replace(MEMORY_FILE)\n            except Exception as e:\n                print(f\"[MemoryManager Error] 메모리 저장 실패: {e}\")"
  ],
  "config": [
    "core/config.py",
    10,
    "# 프로젝트 루트 디렉터리 경로 (.env 파일 위치)\nBASE_DIR = Path(__file__).resolve().parent.parent\n\n# .env 파일 로드\nload_dotenv(BASE_DIR / \".env\")\n\nclass Settings:\n    # 비서 및 사용자 기본 정보 (개인정보 보호를 위해 실제 이름/호칭은 .env에서만 설정)\n    BOT_NAME: str = os.getenv(\"BOT_NAME\", \"피루 (Piru)\")\n    USER_NAME: str = os.getenv(\"USER_NAME\", \"사용자\").strip() or \"사용자\"\n    USER_CALL_NAME: str = os.getenv(\"USER_CALL_NAME\", \"사용자님\").strip() or \"사용자님\"\n    USER_GOAL: str = os.getenv(\"USER_GOAL\", \"\").strip()"
  ],
  "token": [
    "server.py",
    45,
    "def verify_access_token(request: Request) -> None:\n    \"\"\"PIRU_ACCESS_TOKEN이 설정된 경우 Bearer 헤더 또는 ?token= 쿼리를 검증합니다.\"\"\"\n    expected = settings.PIRU_ACCESS_TOKEN\n    if not expected:\n        return\n    auth_header = request.headers.get(\"Authorization\", \"\")\n    bearer = auth_header[7:].strip() if auth_header.startswith(\"Bearer \") else \"\"\n    query_token = request.query_params.get(\"token\", \"\").strip()\n    if bearer != expected and query_token != expected:\n        raise HTTPException(status_code=401, detail=\"유효한 PIRU_ACCESS_TOKEN이 필요합니다.\")"
  ],
  "test": [
    "tests/test_boot_shell.py",
    27,
    "def load_tests(loader, suite, pattern):\n    # 일반 unittest 실행도 프로젝트의 data/ 대신 복제한 임시 루트를 사용합니다.\n    if os.environ.get(\"PIRU_BOOT_TEST_ROOT\") == str(PROJECT) and not (PROJECT / \".env\").exists():\n        return suite\n\n    def isolated():\n        with tempfile.TemporaryDirectory(prefix=\"piru-boot-tests-\") as directory:\n            root = Path(directory)\n            for name in (\"core\", \"tools\", \"voice\", \"tests\"):\n                shutil.copytree(PROJECT / name, root / name, ignore=shutil.ignore_patterns(\"__pycache__\"))\n            for name in (\"server.py\", \"setup_boot_shell.py\"):\n                shutil.copy2(PROJECT / name, root / name)\n            env = {**os.environ, \"PIRU_BOOT_TEST_ROOT\": str(root), \"PYTHONUTF8\": \"1\", \"GEMINI_API_KEY\": \"\"}\n            env.pop(\"PYTHONPATH\", None)\n            result = subprocess.run(\n                [sys.executable, \"-m\", \"unittest\", \"discover\", \"-s\", \"tests\", \"-p\", \"test_boot_shell.py\", \"-v\"],\n                cwd=root, env=env, capture_output=True, encoding=\"utf-8\", timeout=90,\n            )\n            if result.returncode:\n                raise AssertionError(result.stdout + result.stderr)\n            print(result.stderr)"
  ],
  "clock": [
    "tools/plugins/datetime_tool.py",
    27,
    "    async def execute(self, **kwargs) -> Dict[str, str]:\n        now = datetime.now()\n        weekdays = [\"월요일\", \"화요일\", \"수요일\", \"목요일\", \"금요일\", \"토요일\", \"일요일\"]\n        weekday_str = weekdays[now.weekday()]\n\n        return {\n            \"datetime\": now.strftime(\"%Y년 %m월 %d일 %H시 %M분 %S초\"),\n            \"date\": now.strftime(\"%Y-%m-%d\"),\n            \"time\": now.strftime(\"%H:%M:%S\"),\n            \"weekday\": weekday_str\n        }"
  ],
  "tts-sdk": [
    "voice/tts.py",
    343,
    "            contents=prompt,\n            config=types.GenerateContentConfig(\n                response_modalities=[\"AUDIO\"],\n                speech_config=types.SpeechConfig(\n                    voice_config=types.VoiceConfig(\n                        prebuilt_voice_config=types.PrebuiltVoiceConfig(\n                            voice_name=self.gemini_voice\n                        )\n                    )\n                ),\n            ),\n        )\n        audio_data = None\n        mime = \"\"\n        for cand in (resp.candidates or []):\n            for part in (cand.content.parts or []):\n                if getattr(part, \"inline_data\", None) and part.inline_data.data:\n                    audio_data = part.inline_data.data\n                    mime = part.inline_data.mime_type or \"\"\n                    break\n            if audio_data:\n                break\n        if not audio_data:\n            return False\n\n        output_path.parent.mkdir(parents=True, exist_ok=True)\n        if \"wav\" in mime.lower():\n            output_path.write_bytes(audio_data)\n        else:\n            self._write_pcm_wav(audio_data, output_path, sample_rate=24000)\n        return output_path.exists() and output_path.stat().st_size > 0"
  ],
  "tts-cooldown": [
    "voice/tts.py",
    375,
    "    async def synthesize_gemini_wav(self, text: str, output_path: Path, *, timeout: float = 15.0) -> bool:\n        \"\"\"Gemini 2.5 Native TTS(기본 Kore 중음)로 자연스러운 24kHz WAV 파일을 생성합니다.\"\"\"\n        global _gemini_tts_cooldown_until\n        if time.monotonic() < _gemini_tts_cooldown_until:\n            return False\n        try:\n            return await asyncio.wait_for(\n                asyncio.to_thread(self._synthesize_gemini_sync, text, output_path),\n                timeout=timeout,\n            )\n        except Exception as e:\n            err = str(e)\n            if \"429\" in err or \"RESOURCE_EXHAUSTED\" in err:\n                _gemini_tts_cooldown_until = time.monotonic() + GEMINI_TTS_429_COOLDOWN_SEC\n                print(\"[PiruTTS Fallback] Gemini TTS 일일/분당 한도 초과(429) -> 5분간 불필요한 재시도 생략 후 Edge-TTS 전환\")"
  ]
};
