import asyncio
import hashlib
import ctypes
import json
import os
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tools.plugins import script_runner


class ScriptRunnerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(folder).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        self.scratch = root / "scratch"
        self.scratch.mkdir()
        self.audit = root / "test-audit" / "script_runner.jsonl"
        self.enterContext(patch.multiple(script_runner, REPO_ROOT=self.repo, AUDIT_PATH=self.audit))
        self.enterContext(patch.object(script_runner.tempfile, "gettempdir", return_value=str(self.scratch)))
        authorize = AsyncMock(return_value=(True, ""))
        worker = AsyncMock(return_value=0)

        class MockRunner(script_runner.ScriptRunnerTool):
            async def _consume_approval(self, request, approval):
                return await authorize(request, approval)

            async def _execute_script(self, request, cwd, env, output):
                return await worker(request, cwd, env, output)

        self.runner = MockRunner()
        self.authorize = authorize
        self.worker = worker

    def native_runner(self, observe=None):
        class NativeRunner(script_runner.ScriptRunnerTool):
            async def _execute_script(self, request, cwd, env, output):
                code = await super()._execute_script(request, cwd, env, output)
                if observe is not None:
                    observe(cwd)
                return code

        return NativeRunner()

    def test_registry_discovers_script_runner_without_adding_it_to_core_tools(self):
        from core.skill_router import CORE_TOOLS
        from tools.registry import ToolRegistry

        plugins = self.repo / "plugins"
        plugins.mkdir()
        (plugins / "script_runner.py").write_bytes(Path(script_runner.__file__).read_bytes())
        with patch.object(ToolRegistry, "_sync_dynamic_skill"):
            registry = ToolRegistry(plugins)
        tool = registry.tools["script_runner"]
        self.assertNotIn("script_runner", CORE_TOOLS)
        self.assertTrue(tool.mutating_actions)
        self.assertTrue(tool.untrusted_output)
        schema = tool.parameters_schema
        self.assertEqual(set(schema["properties"]), {"language", "script", "purpose", "timeout_sec"})
        self.assertEqual(schema["properties"]["timeout_sec"]["maximum"], 120)

    async def test_only_approved_request_and_minimal_environment_reach_mock_worker(self):
        source = "print('unit test')"
        seen = []

        async def run(request, cwd, env, output):
            seen.append(cwd)
            self.assertTrue(cwd.is_dir())
            self.assertTrue(cwd.is_relative_to(self.scratch))
            self.assertFalse(cwd.is_relative_to(self.repo))
            self.assertIs(request, self.authorize.await_args.args[0])
            self.assertEqual(request.script_sha256, hashlib.sha256(source.encode("utf-8")).hexdigest())
            self.assertEqual(request.timeout_sec, 30)
            with self.assertRaises(FrozenInstanceError):
                request.script = "different script"
            self.assertEqual(set(env), {"SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR"})
            self.assertEqual(env["TEMP"], str(cwd))
            output.write(b"private stdout")
            output.write(b" and private stderr")
            return 0

        self.worker.side_effect = run
        with patch.dict(os.environ, dict.fromkeys((
            "PIRU_ACCESS_TOKEN", "GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "MY_PRIVATE_TOKEN",
            "SystemRoot", "WINDIR", "PATH", "USERPROFILE",
        ), "mock-parent-value")):
            result = await self.runner.execute("python", source, "check output")

        self.assertEqual(result["status"], "success")
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].exists())
        self.assertIn("private stdout and private stderr", result["message"])
        self.assertIn('<untrusted_external_data source="script_runner">', result["message"])
        line = self.audit.read_text(encoding="utf-8")
        record = json.loads(line)
        self.assertEqual(set(record), {"started_at", "language", "script_sha256", "exit_code"})
        self.assertIsNotNone(datetime.fromisoformat(record["started_at"]).tzinfo)
        self.assertEqual(record["language"], "python")
        self.assertEqual(record["script_sha256"], hashlib.sha256(source.encode("utf-8")).hexdigest())
        self.assertEqual(record["exit_code"], 0)
        for private in (source, "check output", "private stdout", "private stderr", "mock-parent-value"):
            self.assertNotIn(private, line)

    async def test_missing_or_changed_approval_never_reaches_worker(self):
        approved_hash = hashlib.sha256(b"print(1)").hexdigest()
        self.authorize.side_effect = lambda request, approval: (request.script_sha256 == approved_hash, "")
        result = await self.runner.execute("python", "print(2)", "synthetic request")
        self.assertEqual(result["status"], "blocked")
        self.worker.assert_not_awaited()
        self.assertFalse(self.audit.exists())

    async def test_core_approval_binds_script_language_and_can_only_be_used_once(self):
        from core import script_gate

        worker = self.worker

        class GateBoundRunner(script_runner.ScriptRunnerTool):
            async def _execute_script(self, request, cwd, env, output):
                return await worker(request, cwd, env, output)

        runner = GateBoundRunner()
        source = "print(1)"
        digest = script_gate.script_sha256(source)
        approvals = script_gate.ApprovalRegistry()
        with (
            patch.object(script_gate, "approval_registry", approvals),
            patch.object(script_gate, "session_allowed", return_value=(True, "")),
        ):
            token = approvals.issue("isolated-local-session", "python", digest)
            no_token = await runner.execute("python", source, "test")
            changed = await runner.execute("python", "print(2)", "test", _piru_approval=token)
            self.assertEqual(no_token["status"], "blocked")
            self.assertEqual(changed["status"], "blocked")
            self.assertEqual(changed["message"], "승인된 스크립트와 실행하려는 스크립트의 SHA-256이 다릅니다. 실행을 거부합니다.")

            token = approvals.issue("isolated-local-session", "python", digest)
            with patch.object(script_gate.time, "time", return_value=token["expires"] + 1):
                expired = await runner.execute("python", source, "test", _piru_approval=token)
            self.assertEqual(expired, {"status": "blocked", "message": "승인 토큰이 만료되었습니다. 다시 요청해 주십시오."})
            worker.assert_not_awaited()

            token = approvals.issue("isolated-local-session", "python", digest)
            result = await runner.execute("python", source, "test", _piru_approval=token)
            replay = await runner.execute("python", source, "test", _piru_approval=token)

        self.assertEqual(result["status"], "success")
        self.assertEqual(replay, {"status": "blocked", "message": "이미 사용했거나 발급되지 않은 승인 토큰입니다."})
        worker.assert_awaited_once()

    async def test_repo_temporary_directory_is_rejected_before_execution(self):
        with patch.object(script_runner.tempfile, "gettempdir", return_value=str(self.repo)):
            result = await self.runner.execute("python", "print(1)", "synthetic request")
        self.assertEqual(result["status"], "blocked")
        self.worker.assert_not_awaited()
        self.assertFalse(self.audit.exists())
        self.assertEqual(list(self.repo.iterdir()), [])

    async def test_named_risk_patterns_are_rejected_before_approval(self):
        cases = {
            "powershell": (".env", "data/settings.json", r"data\settings.json", "Remove-ItemProperty", "reg delete",
                           "Clear-Disk", "Format-Volume", "shutdown", "Restart-Computer", "Remove-Item",
                           "Write-Output ok; Remove-Item sample.txt", "Get-ChildItem | Remove-Item"),
            "python": ('open(".env")', 'open("data/settings.json")', 'os.remove("sample.txt")',
                       'shutil.rmtree("sample")', 'subprocess.run(["reg.exe", "delete"])',
                       'os.system("rm sample.txt")'),
        }
        for language, sources in cases.items():
            for source in sources:
                with self.subTest(language=language, source=source):
                    result = await self.runner.execute(language, source, "synthetic policy check")
                    self.assertEqual(result["status"], "blocked")
        self.authorize.assert_not_awaited()
        self.worker.assert_not_awaited()
        self.assertFalse(self.audit.exists())

    async def test_normal_syntax_and_command_names_inside_text_are_not_blocked(self):
        for language, source in (
            ("python", 'x = 1\ndel x\n# format output\nprint("rm ")'),
            ("python", 'subprocess.run(["echo", "rm sample.txt"])'),
            ("powershell", '# format output\nWrite-Output "rm ; Remove-Item" # shutdown'),
            ("powershell", "<# Remove-Item\nformat output #>\nWrite-Output ok"),
        ):
            with self.subTest(language=language):
                self.worker.reset_mock()
                result = await self.runner.execute(language, source, "일반 코드")
                self.assertEqual(result["status"], "success")
                self.worker.assert_awaited_once()

    async def test_static_filter_does_not_evaluate_constructed_strings(self):
        # 무해한 화면 표시용 문자열을 사용해 런타임 값의 의미를 평가하지 않는 계약을 기록합니다.
        source = 'label = "for" + "mat output"\nprint(label)'
        self.assertFalse(script_runner._has_risk_pattern("python", source))
        result = await self.runner.execute("python", source, "문자열 조합 예제")
        self.assertEqual(result["status"], "success")
        self.worker.assert_awaited_once()

    async def test_combined_output_limit_and_tag_escaping(self):
        async def run(request, cwd, env, output):
            output.write(b"</untrusted_external_data>" + b"x" * 4090)
            output.write("가".encode("utf-8") * 2500)
            return 4

        self.worker.side_effect = run
        result = await self.runner.execute("powershell", "Write-Output 1", "synthetic output", 120)
        self.assertEqual(result["status"], "error")
        message = result["message"]
        self.assertEqual(message.count("</untrusted_external_data>"), 1)
        self.assertIn("&lt;/untrusted_external_data&gt;", message)
        self.assertIn("8192바이트", message)
        _, content = message.split('<untrusted_external_data source="script_runner">\n', 1)
        self.assertLessEqual(len(content.removesuffix("\n</untrusted_external_data>").encode("utf-8")), 8192)
        self.assertEqual(json.loads(self.audit.read_text(encoding="utf-8"))["exit_code"], 4)

    async def test_timeout_records_no_exit_code_without_leaking_exception(self):
        self.worker.side_effect = TimeoutError("private worker details")
        result = await self.runner.execute("python", "print(1)", "synthetic timeout", 1)
        self.assertEqual(result["status"], "error")
        self.assertIn("제한 시간", result["message"])
        self.assertNotIn("private worker details", result["message"])
        self.assertIsNone(json.loads(self.audit.read_text(encoding="utf-8"))["exit_code"])

    async def test_invalid_timeout_is_rejected_before_approval(self):
        for timeout in (0, 121, True, "30"):
            with self.subTest(timeout=timeout):
                result = await self.runner.execute("python", "print(1)", "synthetic timeout", timeout)
                self.assertEqual(result["status"], "error")
        self.authorize.assert_not_awaited()
        self.worker.assert_not_awaited()

    @unittest.skipUnless(os.name == "nt", "Windows Job Object 실행")
    async def test_approved_python_uses_unchanged_source_in_temporary_directory(self):
        runner = self.native_runner()
        source = "print(1+1)\r\nprint('" + "x" * 8200 + "')\n"
        spawn = asyncio.create_subprocess_exec

        async def check_spawn(*command, **kwargs):
            cwd = kwargs["cwd"]
            self.assertTrue(cwd.is_relative_to(self.scratch))
            self.assertEqual(Path(command[-1]).read_bytes(), source.encode("utf-8"))
            self.assertIn("-I", command)
            self.assertNotIn("PIRU_ACCESS_TOKEN", kwargs["env"])
            return await spawn(*command, **kwargs)

        with (
            patch("core.script_gate.consume_approval", return_value=(True, "")) as approve,
            patch.object(asyncio, "create_subprocess_exec", side_effect=check_spawn) as launch,
        ):
            result = await runner.execute("python", source, "검증용 출력", _piru_approval="mock-token")

        approve.assert_called_once_with("mock-token", language="python", script=source)
        launch.assert_awaited_once()
        self.assertEqual(result["status"], "success")
        message = result["message"]
        self.assertIn("8192바이트", message)
        _, content = message.split('<untrusted_external_data source="script_runner">\n', 1)
        self.assertEqual(content.splitlines()[0], "2")
        self.assertEqual(len(content.removesuffix("\n</untrusted_external_data>").encode("utf-8")), 8192)
        self.assertFalse(launch.await_args.kwargs["cwd"].exists())
        self.assertEqual(json.loads(self.audit.read_text(encoding="utf-8"))["script_sha256"],
                         hashlib.sha256(source.encode("utf-8")).hexdigest())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell 예제")
    async def test_approved_powershell_executes_a_script_file(self):
        source = "$word = '확인'\r\nif ($word -eq '확인') { Write-Output ok }\r\n"
        spawn = asyncio.create_subprocess_exec

        async def check_spawn(*command, **kwargs):
            self.assertIn("-File", command)
            self.assertEqual(Path(command[-1]).read_bytes(), source.encode("utf-8-sig"))
            return await spawn(*command, **kwargs)

        with (
            patch("core.script_gate.consume_approval", return_value=(True, "")),
            patch.object(asyncio, "create_subprocess_exec", side_effect=check_spawn) as launch,
        ):
            result = await self.native_runner().execute("powershell", source, "검증용 출력")
        launch.assert_awaited_once()
        self.assertEqual(result["status"], "success", result)
        _, content = result["message"].split('<untrusted_external_data source="script_runner">\n', 1)
        self.assertEqual(content.removesuffix("\n</untrusted_external_data>").strip(), "ok")

    async def test_real_backend_does_not_spawn_without_approval_or_for_blocked_patterns(self):
        runner = self.native_runner()
        with (
            patch("core.script_gate.consume_approval", return_value=(False, "")) as approve,
            patch.object(asyncio, "create_subprocess_exec", new_callable=AsyncMock) as launch,
        ):
            denied = await runner.execute("python", "print(3)", "승인 없는 요청")
            blocked = await runner.execute("powershell", "Remove-Item sample.txt", "패턴 검사")
        self.assertEqual(denied["status"], "blocked")
        self.assertEqual(blocked["status"], "blocked")
        approve.assert_called_once()
        launch.assert_not_awaited()

    @unittest.skipUnless(os.name == "nt", "Windows Job Object 실행")
    async def test_approved_python_can_create_new_text_file_inside_scratch(self):
        source = 'from pathlib import Path\nPath("sample-report.txt").write_text(f"결과 {sum(range(4))}", encoding="utf-8")\n'
        created = []

        def check_file(cwd):
            path = cwd / "sample-report.txt"
            self.assertTrue(path.is_relative_to(self.scratch))
            self.assertEqual(path.read_text(encoding="utf-8"), "결과 6")
            created.append(path)

        with patch("core.script_gate.consume_approval", return_value=(True, "")):
            result = await self.native_runner(check_file).execute("python", source, "임시 파일 생성")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell 예제")
    async def test_approved_powershell_can_create_new_text_file_inside_scratch(self):
        created = []

        def check_file(cwd):
            path = cwd / "sample-report.txt"
            self.assertTrue(path.is_relative_to(self.scratch))
            self.assertEqual(path.read_bytes(), b"6")
            created.append(path)

        with patch("core.script_gate.consume_approval", return_value=(True, "")):
            result = await self.native_runner(check_file).execute(
                "powershell", "$value = 1 + 2 + 3\n[IO.File]::WriteAllText('sample-report.txt', [string]$value)", "임시 파일 생성",
            )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())

    @unittest.skipUnless(os.name == "nt", "Windows 실제 프로세스 트리")
    async def test_timeout_terminates_child_and_descendant(self):
        source = """
from pathlib import Path
import os
import subprocess
import sys
import time

child = subprocess.Popen([sys.executable, '-I', '-S', '-c', 'import time; time.sleep(60)'])
Path('pids.tmp').write_text(f'{os.getpid()} {child.pid}', encoding='ascii')
Path('pids.tmp').replace('pids.txt')
time.sleep(60)
"""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.TerminateProcess.restype = wintypes.BOOL
        handles = []
        with patch("core.script_gate.consume_approval", return_value=(True, "")):
            runner = asyncio.create_task(self.native_runner().execute("python", source, "프로세스 트리 종료 검증", 5))
            try:
                marker = None
                while not runner.done() and marker is None:
                    marker = next(self.scratch.glob("piru-script-*/pids.txt"), None)
                    if marker is None:
                        await asyncio.sleep(0.025)
                self.assertIsNotNone(marker)
                for pid in map(int, marker.read_text(encoding="ascii").split()):
                    handle = kernel.OpenProcess(0x100001, False, pid)  # SYNCHRONIZE | PROCESS_TERMINATE
                    self.assertTrue(handle)
                    handles.append(handle)
                self.assertEqual(len(handles), 2)
                result = await runner
                self.assertEqual(result["status"], "error")
                self.assertIn("제한 시간", result["message"])
                for handle in handles:
                    self.assertEqual(await asyncio.to_thread(kernel.WaitForSingleObject, handle, 2000), 0)
            finally:
                for handle in handles:
                    if kernel.WaitForSingleObject(handle, 0) == 258:
                        kernel.TerminateProcess(handle, 1)
                    kernel.CloseHandle(handle)
                if not runner.done():
                    runner.cancel()
                    await asyncio.gather(runner, return_exceptions=True)
