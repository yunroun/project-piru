import asyncio
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.plugins import pc_controller


class PCControllerLaunchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="piru-test-pc-launch-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.tool = pc_controller.PCControllerTool()
        self.popen = self.enterContext(patch.object(pc_controller.subprocess, "Popen"))

    def make_executable(self, relative_path):
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return str(path)

    async def test_shell_metacharacters_and_unlisted_targets_are_rejected(self):
        for target in (
            "notepad & calc", "notepad; calc", "notepad | calc", ";", "|", "&",
            "notepad argument", "unknown.exe", str(self.root / "notepad.exe"),
        ):
            with self.subTest(target=target):
                result = await self.tool.execute(action="open_app", target=target)
                self.assertEqual(result["status"], "error")
                self.popen.assert_not_called()

    async def test_known_aliases_use_the_same_executable_without_a_shell(self):
        executable = self.make_executable("System32/notepad.exe")
        with patch.dict(pc_controller.APP_INSTALL_PATHS, {"notepad": ((executable,),)}):
            for target in ("메모장", "  NoTePaD.ExE  "):
                with self.subTest(target=target):
                    self.popen.reset_mock()
                    result = await self.tool.execute(action="open_app", target=target)
                    self.assertEqual(result["status"], "success")
                    self.popen.assert_called_once_with([executable], shell=False)

    @unittest.skipUnless(os.name == "nt", "Windows 설치 경로")
    async def test_discord_updater_keeps_its_fixed_arguments_separate(self):
        executable = self.make_executable("User Files/Discord/Update.exe")
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "User Files")}):
            result = await self.tool.execute(action="open_app", target="디스코드")
        self.assertEqual(result["status"], "success")
        self.popen.assert_called_once_with([executable, "--processStart", "Discord.exe"], shell=False)

    async def test_path_fallback_checks_absolute_entries_for_the_allowed_exe(self):
        self.make_executable("code.cmd")
        with (
            patch.dict(pc_controller.APP_INSTALL_PATHS, {"code": ()}),
            patch.object(pc_controller.os, "get_exec_path", return_value=["", "relative", str(self.root)]),
        ):
            result = await self.tool.execute(action="open_app", target="vscode")
            self.assertEqual(result["status"], "error")
            self.popen.assert_not_called()
            executable = self.make_executable("code.exe")
            result = await self.tool.execute(action="open_app", target="vscode")
        self.assertEqual(result["status"], "success")
        self.popen.assert_called_once_with([executable], shell=False)

    async def test_paint_keeps_path_fallback_when_system32_has_no_executable(self):
        executable = self.make_executable("WindowsApps/mspaint.exe")
        with (
            patch.dict(os.environ, {"SystemRoot": str(self.root / "Windows")}),
            patch.object(pc_controller.os, "get_exec_path", return_value=[str(self.root / "WindowsApps")]),
        ):
            result = await self.tool.execute(action="open_app", target="그림판")
        self.assertEqual(result["status"], "success")
        self.popen.assert_called_once_with([executable], shell=False)

    async def test_browser_actions_pass_the_url_as_one_argument(self):
        chrome = self.make_executable("Browser Files/chrome.exe")
        edge = self.make_executable("Browser Files/msedge.exe")
        search_result = "https://example.invalid/?first=1&second=2"
        installs = {"chrome": ((chrome,),), "msedge": ((edge,),)}
        with (
            patch.dict(pc_controller.APP_INSTALL_PATHS, installs),
            patch.object(self.tool, "_get_first_search_site_url", return_value=search_result),
            patch.object(self.tool, "_get_youtube_channel_url", return_value="https://www.youtube.com/@example"),
            patch.object(self.tool, "_get_youtube_video_id", return_value="abcdefghijk"),
        ):
            cases = (
                ("search_and_open_first_site", "검색어", "chrome", True, [chrome, "--new-window", "--", search_result]),
                ("open_youtube_channel", "채널", "edge", False, [edge, "--", "https://www.youtube.com/@example"]),
                ("play_youtube_first", "동영상", "default", True,
                 [edge, "--new-window", "--", "https://www.youtube.com/watch?v=abcdefghijk"]),
                ("open_website", "example.invalid:8443", "edge", False, [edge, "--", "https://example.invalid:8443"]),
            )
            for action, target, browser, new_window, arguments in cases:
                with self.subTest(action=action):
                    self.popen.reset_mock()
                    result = await self.tool.execute(action=action, target=target, browser=browser, new_window=new_window)
                    self.assertEqual(result["status"], "success")
                    self.popen.assert_called_once_with(arguments, shell=False)

    async def test_browser_rejects_non_web_schemes(self):
        result = await self.tool.execute(action="open_website", target="file:///example.txt")
        self.assertEqual(result["status"], "error")
        self.popen.assert_not_called()

    async def test_option_like_url_is_one_argument_after_the_separator(self):
        executable = self.make_executable("Browser Files/chrome.exe")
        url = "https://example.invalid/--preview?mode=--test%20value"
        with patch.dict(pc_controller.APP_INSTALL_PATHS, {"chrome": ((executable,),)}):
            result = await self.tool.execute(action="open_website", target=url)
        self.assertEqual(result["status"], "success")
        self.popen.assert_called_once_with([executable, "--new-window", "--", url], shell=False)

    async def test_direct_urls_with_whitespace_or_control_characters_are_rejected(self):
        url = "https://example.invalid/page"
        for target in (
            f" {url}", f"{url}\n", f"{url}\r", f"{url}\t", f"{url} x",
            "https://example.invalid/pa\nge", "https://example.invalid/pa\rge",
            f"{url}\x00", f"{url}\x7f", f"{url}\x80", f"{url}\u00a0x",
        ):
            with self.subTest(target=target):
                result = await self.tool.execute(action="open_website", target=target)
                self.assertEqual(result["status"], "error")
                self.assertIn("공백 또는 제어 문자", result["message"])
                self.popen.assert_not_called()

    async def test_browser_rejects_control_characters_in_search_results(self):
        with patch.object(self.tool, "_get_first_search_site_url", return_value="https://example.invalid/a\tb"):
            result = await self.tool.execute(action="search_and_open_first_site", target="검색어")
        self.assertEqual(result["status"], "error")
        self.assertIn("공백 또는 제어 문자", result["message"])
        self.popen.assert_not_called()

    async def test_brightness_uses_powershell_under_system_root(self):
        verified = subprocess.CompletedProcess([], 0, stdout="VERIFIED 45\n", stderr="")
        with (
            patch.dict(os.environ, {"SystemRoot": r"D:\Windows Installation"}),
            patch.object(pc_controller.subprocess, "run", return_value=verified) as run,
        ):
            result = await self.tool.execute(action="set_brightness", target="45")
        self.assertEqual(result["status"], "success")
        run.assert_called_once()
        arguments = run.call_args.args[0]
        self.assertEqual(arguments[:4], [
            r"D:\Windows Installation\System32\WindowsPowerShell\v1.0\powershell.exe",
            "-NoProfile", "-NonInteractive", "-Command",
        ])
        self.assertIn("$target = [byte]45", arguments[4])
        self.assertIn("Invoke-CimMethod", arguments[4])
        self.assertIn("$panel.CurrentBrightness", arguments[4])
        self.assertFalse(run.call_args.kwargs["shell"])

    async def test_brightness_reports_setting_failures_and_invalid_results(self):
        cases = (
            (1, "", "WMI lookup failed", "종료 코드 1"),
            (1, "VERIFIED 70", "PowerShell error stream", "종료 코드 1"),
            (2, "UNSUPPORTED", "", "활성 디스플레이가 없습니다"),
            (3, "METHOD_FAILED", "", "밝기 변경을 거부했습니다"),
            (1, "SET_UNVERIFIED", "PowerShell error stream", "종료 코드 1"),
            (0, "", "", "결과를 확인하지 못했습니다"),
            (0, "VERIFIED 101", "", "결과를 확인하지 못했습니다"),
        )
        for code, stdout, stderr, message in cases:
            with self.subTest(code=code, stdout=stdout, stderr=stderr):
                completed = subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)
                with (
                    patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}),
                    patch.object(pc_controller.subprocess, "run", return_value=completed),
                ):
                    result = await self.tool.execute(action="set_brightness", target="70")
                self.assertEqual(result["status"], "error")
                self.assertIn(message, result["message"])

    async def test_brightness_reports_verified_nearest_step_despite_stderr_warning(self):
        completed = subprocess.CompletedProcess([], 0, stdout="VERIFIED 68\n", stderr="WARNING: display driver warning")
        with (
            patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}),
            patch.object(pc_controller.subprocess, "run", return_value=completed),
        ):
            result = await self.tool.execute(action="set_brightness", target="70")
        self.assertEqual(result["status"], "success")
        self.assertIn("68%", result["message"])
        self.assertNotIn("70%", result["message"])

    async def test_brightness_reports_accepted_setting_when_readback_is_unavailable(self):
        completed = subprocess.CompletedProcess([], 0, stdout="SET_UNVERIFIED\n", stderr="")
        with (
            patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}),
            patch.object(pc_controller.subprocess, "run", return_value=completed),
        ):
            result = await self.tool.execute(action="set_brightness", target="70")
        self.assertEqual(result["status"], "success")
        self.assertIn("70%로 설정하는 요청이 완료됐습니다", result["message"])
        self.assertIn("실제 밝기는 확인하지 못했습니다", result["message"])

    async def test_brightness_rejects_relative_system_root(self):
        with (
            patch.dict(os.environ, {"SystemRoot": r"\Windows"}),
            patch.object(pc_controller.subprocess, "run") as run,
        ):
            result = await self.tool.execute(action="set_brightness", target="45")
        self.assertEqual(result["status"], "error")
        run.assert_not_called()


@unittest.skipUnless(os.name == "nt", "Windows PowerShell에서 모의 WMI 읽기 확인")
class BrightnessReadbackScriptTest(unittest.TestCase):
    def setUp(self):
        tool = pc_controller.PCControllerTool()
        with patch.object(pc_controller.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, stdout="VERIFIED 70", stderr="",
        )) as capture:
            asyncio.run(tool.execute(action="set_brightness", target="70"))
        self.command = capture.call_args.args[0]

    def run_mock_wmi(self, setup):
        stubs = """
$script:readCount = 0
function Get-CimInstance {
    param($Namespace, $ClassName, $OperationTimeoutSec)
    if ($ClassName -eq 'WmiMonitorBrightnessMethods') {
        if (-not $mockNoDisplay) { [pscustomobject]@{ Active = $true; InstanceName = 'mock-panel' } }
    } elseif ($ClassName -eq 'WmiMonitorBrightness') {
        $script:readCount++
        Write-Host "READ $script:readCount"
        if ($OperationTimeoutSec -ne 1) { throw 'Unexpected CIM timeout' }
        if ($mockReadError) { throw 'Mock WMI read-back is unsupported' }
        $index = [Math]::Min($script:readCount - 1, $mockLevels.Count - 1)
        [pscustomobject]@{ Active = $true; InstanceName = 'mock-panel'; CurrentBrightness = $mockLevels[$index]; Level = $mockSteps }
    } else { throw 'Unexpected CIM class' }
}
function Invoke-CimMethod {
    [CmdletBinding()]
    param($InputObject, $MethodName, $Arguments)
    if ($mockSetError) { Write-Error 'Mock brightness setting failed' }
    if (-not $mockVoidResult) { [pscustomobject]@{ ReturnValue = $mockSetCode } }
}
function Start-Sleep {
    param($Milliseconds)
    Write-Host "WAIT $Milliseconds"
}
"""
        defaults = "$mockNoDisplay = $false\n$mockReadError = $false\n$mockSetCode = 0\n$mockSteps = @(65,68,70,75)\n"
        command = [*self.command[:-1], defaults + setup + "\n" + stubs + self.command[-1]]
        return subprocess.run(command, capture_output=True, text=True, timeout=8)

    def test_only_nearest_supported_steps_are_verified(self):
        for level, steps, status in (
            (68, "65,68,75", "VERIFIED 68"),
            (72, "68,72,80", "VERIFIED 72"),
            (65, "65,68,75", "SET_UNVERIFIED"),
            (69, "65,68,75", "SET_UNVERIFIED"),
        ):
            with self.subTest(level=level, steps=steps):
                result = self.run_mock_wmi(f"$mockLevels = @({level})\n$mockSteps = @({steps})")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[-1], status, result.stderr)

    def test_delayed_readback_is_verified_after_short_retries(self):
        result = self.run_mock_wmi("$mockLevels = @(65,68,70)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["READ 1", "WAIT 150", "READ 2", "WAIT 150", "READ 3", "VERIFIED 70"])

    def test_empty_or_void_return_value_still_polls_for_readback(self):
        for setup in ("$mockSetCode = $null", "$mockSetCode = ''", "$mockVoidResult = $true"):
            with self.subTest(setup=setup):
                result = self.run_mock_wmi(f"{setup}\n$mockLevels = @(65,70)")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr.strip(), "")
                self.assertEqual(result.stdout.splitlines(), ["READ 1", "WAIT 150", "READ 2", "VERIFIED 70"])

    def test_unavailable_readback_ends_with_accepted_setting_after_three_attempts(self):
        result = self.run_mock_wmi("$mockReadError = $true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["READ 1", "WAIT 150", "READ 2", "WAIT 150", "READ 3", "SET_UNVERIFIED"])

    def test_failed_setting_never_attempts_readback(self):
        for setup, code, status in (("$mockNoDisplay = $true", 2, "UNSUPPORTED"),
                                    ("$mockSetCode = 1", 3, "METHOD_FAILED")):
            with self.subTest(setup=setup):
                result = self.run_mock_wmi(setup)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stdout.strip(), status)

    def test_setting_error_with_void_result_never_attempts_readback(self):
        result = self.run_mock_wmi("$mockSetError = $true\n$mockVoidResult = $true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Mock brightness setting failed", result.stderr)
        self.assertEqual(result.stdout.strip(), "")
