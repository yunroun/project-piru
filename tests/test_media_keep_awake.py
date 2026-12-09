"""백그라운드 미디어 재생 절전 방지 (core/media_activity.py + core/sleep_watcher.py) 시나리오 테스트.

실제 오디오 장치·Windows 전원 요청·허브는 건드리지 않는다 (sampler / 전원 요청 / 시계를 가짜로 교체).
시나리오:
  1) 포커스된 브라우저 창에서 재생
  2) 다른 창을 클릭해 브라우저가 비활성·가려진 상태에서 재생 (Video Wake Lock 해제 + powercfg 관리자 권한 실패)
  3) 재생 중지 / 브라우저 종료 → 유예 시간 뒤 Windows 기본 전원 설정으로 복귀
"""
import os
import unittest
from unittest.mock import Mock, call, patch

from core import sleep_watcher
from core.media_activity import AUDIBLE_PEAK, AudioSession, MediaKeepAwake, WindowsPowerRequest, sessions_show_media

CHROME_PLAYING = AudioSession(23600, "chrome.exe", True, 0.03)
CHROME_SILENT = AudioSession(23600, "chrome.exe", True, 0.0)          # 일시정지 직후·AudioContext 만 열린 탭
CHROME_INACTIVE = AudioSession(23600, "chrome.exe", False, 0.0)
MESSENGER_DING = AudioSession(29856, "kakaotalk.exe", True, 0.4)      # 메신저 알림음은 영상 재생이 아님


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeRequest:
    def __init__(self):
        self.held = False
        self.acquired = 0
        self.released = 0
        self.closed = 0

    def acquire(self):
        if not self.held:
            self.acquired += 1
        self.held = True
        return True

    def release(self):
        if self.held:
            self.released += 1
        self.held = False

    def close(self):
        self.closed += 1
        self.release()


class Sampler:
    def __init__(self, sessions=()):
        self.sessions = list(sessions)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return list(self.sessions)


def make_media(sessions=(), grace=60.0, sample=4.0):
    clock, req, sampler = Clock(), FakeRequest(), Sampler(sessions)
    media = MediaKeepAwake(sampler=sampler, request=req, clock=clock, grace_sec=grace, sample_sec=sample,
                           enabled=lambda: True)
    return media, clock, req, sampler


class TestSessionClassification(unittest.TestCase):
    def test_only_audible_browser_or_player_sessions_count(self):
        self.assertTrue(sessions_show_media([CHROME_PLAYING]))
        self.assertTrue(sessions_show_media([AudioSession(1, "msedge.exe", True, 0.2)]))
        self.assertTrue(sessions_show_media([AudioSession(2, "potplayermini64.exe", True, 0.2)]))
        self.assertFalse(sessions_show_media([CHROME_SILENT, CHROME_INACTIVE]))
        self.assertFalse(sessions_show_media([MESSENGER_DING]))
        self.assertFalse(sessions_show_media([AudioSession(0, "", True, 0.5)]))      # 시스템 소리 세션
        self.assertFalse(sessions_show_media([CHROME_PLAYING], exclude_pids={23600}))
        self.assertFalse(sessions_show_media([]))


class TestMediaKeepAwake(unittest.TestCase):
    def test_muted_and_threshold_level_playback_never_acquires_a_request(self):
        media, clock, req, sampler = make_media([CHROME_SILENT])
        self.assertFalse(media.poll())
        sampler.sessions = [AudioSession(CHROME_PLAYING.pid, "chrome.exe", True, AUDIBLE_PEAK)]
        clock.t += 4
        self.assertFalse(media.poll())
        self.assertEqual(req.acquired, 0)
        self.assertIsNone(media.status()["seconds_since_audio"])

    def test_sound_resets_the_full_sixty_second_silence_grace(self):
        media, clock, req, sampler = make_media([CHROME_PLAYING])
        self.assertTrue(media.poll())
        sampler.sessions = [CHROME_SILENT]
        clock.t = 1055
        self.assertTrue(media.poll())
        sampler.sessions = [CHROME_PLAYING]
        clock.t = 1059
        self.assertTrue(media.poll())
        self.assertEqual(media.last_audible_at, 1059)
        sampler.sessions = [CHROME_SILENT]
        clock.t = 1119
        self.assertTrue(media.poll())
        self.assertEqual(media.status()["seconds_since_audio"], 60)
        clock.t = 1119.1
        self.assertFalse(media.poll())
        self.assertEqual((req.acquired, req.released), (1, 1))

    def test_playing_acquires_and_stopping_releases_after_grace(self):
        media, clock, req, sampler = make_media([CHROME_PLAYING])
        self.assertTrue(media.poll())
        self.assertTrue(req.held)

        sampler.sessions = [CHROME_SILENT]            # 재생 멈춤
        clock.t += 30
        self.assertTrue(media.poll())                 # 유예 시간(60초) 안: 라이브의 조용한 구간일 수 있으니 유지
        clock.t += 31
        self.assertFalse(media.poll())                # 유예 초과 → 해제 = Windows 기본 전원 설정으로 복귀
        self.assertEqual((req.acquired, req.released), (1, 1))

    def test_browser_closed_releases(self):
        media, clock, req, sampler = make_media([CHROME_PLAYING])
        media.poll()
        sampler.sessions = []                          # 브라우저 종료: 세션 자체가 사라짐
        clock.t += 61
        self.assertFalse(media.poll())
        self.assertFalse(req.held)

    def test_sampling_is_throttled(self):
        media, clock, _req, sampler = make_media([CHROME_PLAYING], sample=4.0)
        media.poll()
        clock.t += 2
        media.poll()
        self.assertEqual(sampler.calls, 1)
        clock.t += 2
        media.poll()
        self.assertEqual(sampler.calls, 2)

    def test_sampler_failure_never_raises(self):
        media, clock, req, _ = make_media()
        media._sampler = lambda: (_ for _ in ()).throw(OSError("audio service down"))
        self.assertFalse(media.poll())
        self.assertFalse(req.held)

    def test_pause_for_sleep_and_disable(self):
        media, clock, req, _ = make_media([CHROME_PLAYING])
        media.poll()
        media.pause_for_sleep()
        self.assertFalse(req.held)
        clock.t += 4
        self.assertFalse(media.poll())                 # 절전 확정 중에는 다시 잡지 않음
        media.resume()
        self.assertTrue(media.poll(force=True))
        media._enabled = lambda: False                 # PIRU_MEDIA_KEEP_AWAKE=false
        self.assertFalse(media.poll(force=True))


class WatcherScenarioBase(unittest.TestCase):
    STANDBY = 180

    def setUp(self):
        self.watcher = sleep_watcher.PiruSleepWatcher()
        self.media, self.clock, self.req, self.sampler = make_media()
        self.watcher._media = self.media
        self.idle = 170.0
        self.powercfg_media = False                    # 일반 권한: powercfg /requests 실패 → 항상 False
        patches = [
            patch.object(self.watcher, "is_enabled", return_value=True),
            patch.object(self.watcher, "_refresh_timeouts_if_needed",
                         return_value={"standby_idle_sec": self.STANDBY}),
            patch.object(sleep_watcher, "get_idle_seconds", side_effect=lambda: self.idle),
            patch.object(sleep_watcher, "_has_active_media_request", side_effect=lambda: self.powercfg_media),
            patch.object(sleep_watcher.time, "monotonic", side_effect=lambda: self.clock.t),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.launch = self.enterContext(patch.object(self.watcher, "trigger_sleep_sequence", return_value=True))

    def tick(self):
        """감시 타이머 1회 (실제 _wnd_proc 의 TIMER_IDLE_CHECK_ID 처리와 같은 순서)."""
        self.watcher._update_media_keep_awake()
        self.watcher._check_idle_sleep()


class TestWatcherScenarios(WatcherScenarioBase):
    def test_focused_window_playback_blocks_sleep_and_display_off(self):
        self.sampler.sessions = [CHROME_PLAYING]
        self.tick()
        self.launch.assert_not_called()
        self.assertTrue(self.req.held)                 # DISPLAY + SYSTEM 전원 요청 유지

    def test_background_playback_after_clicking_another_window(self):
        # 다른 창(에디터·메신저)을 클릭: 브라우저의 Video Wake Lock 은 풀리고 powercfg 는 관리자 권한이 없어 실패.
        # 예전 로직은 여기서 '재생 없음'으로 보고 절전 연출을 시작했다. 이제는 오디오 세션으로 재생을 감지한다.
        self.sampler.sessions = [MESSENGER_DING, CHROME_PLAYING]
        self.powercfg_media = False
        for _ in range(30):                            # 2초 × 30 = 1분 동안 입력 없이 시청
            self.clock.t += 2
            self.idle += 2
            self.tick()
        self.launch.assert_not_called()
        self.assertTrue(self.req.held)
        self.assertEqual(self.req.acquired, 1)         # 한 번 잡은 요청을 계속 유지 (매 틱 다시 만들지 않음)

    def test_old_behaviour_without_audio_detection_would_sleep(self):
        """대조군: 소리가 없으면(재생 안 함) 기존처럼 Windows 절전 10초 전에 피루 절전 연출이 시작된다."""
        self.sampler.sessions = [CHROME_INACTIVE, MESSENGER_DING]
        self.tick()
        self.launch.assert_called_once_with(reason="idle_170s")
        self.assertFalse(self.req.held)

    def test_stop_playback_restores_normal_sleep_after_full_timeout(self):
        self.sampler.sessions = [CHROME_PLAYING]
        self.tick()
        self.assertTrue(self.req.held)

        self.sampler.sessions = [CHROME_SILENT]        # 영상 일시정지 / 라이브 종료
        stopped_at = self.clock.t
        while self.clock.t - stopped_at <= 60:         # 유예 시간 동안은 유지
            self.clock.t += 2
            self.idle += 2
            self.tick()
        self.assertFalse(self.req.held)                # 요청 해제 → Windows 화면 끄기·절전 설정이 다시 적용
        self.launch.assert_not_called()                # 재생이 끝난 시점부터 절전 시간을 다시 센다

        last_audible = self.media.last_audible_at
        self.clock.t = last_audible + self.STANDBY - 10 - 1
        self.tick()
        self.launch.assert_not_called()
        self.clock.t = last_audible + self.STANDBY - 10
        self.tick()
        self.launch.assert_called_once_with(reason="idle_170s")

    def test_closing_browser_restores_normal_sleep(self):
        self.sampler.sessions = [CHROME_PLAYING]
        self.tick()
        self.sampler.sessions = []
        self.clock.t += 61
        self.tick()
        self.assertFalse(self.req.held)

    def test_locked_session_does_not_hold_display(self):
        self.sampler.sessions = [CHROME_PLAYING]
        self.tick()
        self.watcher._session_is_locked = True
        self.tick()
        self.assertFalse(self.req.held)
        self.watcher._session_is_locked = False
        self.clock.t += 4
        self.tick()
        self.assertTrue(self.req.held)

    def test_sleep_commit_releases_before_entering_sleep(self):
        self.sampler.sessions = [CHROME_PLAYING]
        self.tick()
        held_when_sleeping = []
        self.watcher._overlay_ticket = "t"
        self.watcher._overlay_mode = "sleep"
        from core.sleep_overlay_ui import OverlayEvent
        ev = OverlayEvent(event="sleep_commit", mode="sleep", preview=False)
        with patch.object(sleep_watcher, "enter_windows_sleep",
                          side_effect=lambda **k: held_when_sleeping.append(self.req.held) or True), \
             patch.object(self.watcher, "close_overlay", return_value=True), \
             patch.object(sleep_watcher.time, "sleep"), \
             patch.object(sleep_watcher.threading, "Thread") as thread:
            self.assertTrue(self.watcher.handle_overlay_event(ev, "t"))
            thread.call_args.kwargs["target"]()
        self.assertEqual(held_when_sleeping, [False])
        self.tick()                                     # 절전 중(away)에는 다시 잡지 않음
        self.assertFalse(self.req.held)
        self.watcher._away_started_at = 0.0             # 복귀
        self.clock.t += 4
        self.tick()
        self.assertTrue(self.req.held)

    def test_failed_sleep_commit_releases_before_attempt_and_can_reacquire(self):
        self.sampler.sessions = [CHROME_PLAYING]
        self.tick()
        self.watcher._overlay_ticket = "t"
        self.watcher._overlay_mode = "sleep"
        from core.sleep_overlay_ui import OverlayEvent

        def failed_sleep(**kwargs):
            self.assertFalse(self.req.held)
            self.assertTrue(self.media.suspended)
            return False

        with (patch.object(sleep_watcher, "enter_windows_sleep", side_effect=failed_sleep),
              patch.object(self.watcher, "close_overlay", return_value=True) as close,
              patch.object(sleep_watcher.threading, "Thread") as thread):
            self.assertTrue(self.watcher.handle_overlay_event(OverlayEvent(event="sleep_commit", mode="sleep"), "t"))
            thread.call_args.kwargs["target"]()
        close.assert_called_once_with(ticket="t")
        self.assertFalse(self.req.held)
        self.assertFalse(self.media.suspended)
        self.assertEqual(self.watcher._away_started_at, 0)
        self.clock.t += 4
        self.tick()
        self.assertTrue(self.req.held)

    def test_status_exposes_media_state(self):
        self.sampler.sessions = [CHROME_PLAYING]
        self.tick()
        with patch.object(sleep_watcher, "_latest_code_mtime", return_value=0.0), \
             patch.object(sleep_watcher, "supports_modern_standby", return_value=True):
            status = self.watcher.get_status()
        self.assertTrue(status["media_keep_awake"]["holding"])
        self.assertTrue(status["media_keep_awake"]["playing"])
        self.assertEqual(status["media_keep_awake"], {"enabled": True, "holding": True, "playing": True,
                                                       "seconds_since_audio": 0.0, "grace_sec": 60.0})


@unittest.skipUnless(os.name == "nt", "Win32 message and power request interfaces")
class TestWatcherMessageLoop(WatcherScenarioBase):
    def run_fake_loop(self, messages=(), *, exit_error=None):
        hwnd, instance, power_handle = 42, 43, 44
        user32, kernel32, wtsapi32, gdi32 = Mock(), Mock(), Mock(), Mock()
        dlls = dict(user32=user32, kernel32=kernel32, wtsapi32=wtsapi32, gdi32=gdi32)
        callbacks = []
        pending = iter(messages)
        observed_holds = []
        user32.RegisterClassW.side_effect = lambda definition: callbacks.append(definition._obj.lpfnWndProc) or 1
        user32.CreateWindowExW.return_value = hwnd
        user32.RegisterPowerSettingNotification.return_value = power_handle
        user32.RegisterHotKey.return_value = True
        user32.SetTimer.return_value = 1
        user32.DefWindowProcW.return_value = 0
        kernel32.GetModuleHandleW.return_value = instance
        gdi32.GetStockObject.return_value = None
        user32.LoadCursorW.return_value = None

        def next_message(pointer, *_):
            message = next(pending, None)
            if message is None:
                if exit_error is not None:
                    raise exit_error
                return 0
            pointer._obj.message, pointer._obj.wParam = message
            return 1

        def dispatch(pointer):
            msg = pointer._obj
            callbacks[0](hwnd, msg.message, msg.wParam, 0)
            observed_holds.append(self.req.held)

        user32.GetMessageW.side_effect = next_message
        user32.DispatchMessageW.side_effect = dispatch
        with (patch.object(sleep_watcher.ctypes, "WinDLL", side_effect=lambda name, **_: dlls[name]),
              patch.object(sleep_watcher, "get_current_desktop_name", return_value="Default")):
            if exit_error is None:
                self.watcher._run_loop()
            else:
                with self.assertRaisesRegex(OSError, str(exit_error)):
                    self.watcher._run_loop()
        return observed_holds, user32, wtsapi32

    def test_session_lock_notification_releases_before_the_next_timer_tick(self):
        self.sampler.sessions = [CHROME_PLAYING]
        holds, _, _ = self.run_fake_loop([
            (sleep_watcher.WM_TIMER, sleep_watcher.TIMER_IDLE_CHECK_ID),
            (sleep_watcher.WM_WTSSESSION_CHANGE, sleep_watcher.WTS_SESSION_LOCK),
            (sleep_watcher.WM_TIMER, sleep_watcher.TIMER_IDLE_CHECK_ID),
        ])
        self.assertEqual(holds, [True, False, False])

    def test_message_loop_exit_closes_request_and_unregisters_resources(self):
        for exit_error in (None, OSError("message pump failed")):
            with self.subTest(exit_error=exit_error):
                self.media, self.clock, self.req, self.sampler = make_media([CHROME_PLAYING])
                self.watcher._media = self.media
                holds, user32, wtsapi32 = self.run_fake_loop([
                    (sleep_watcher.WM_TIMER, sleep_watcher.TIMER_IDLE_CHECK_ID),
                ], exit_error=exit_error)
                self.assertEqual(holds, [True])
                self.assertEqual((self.req.closed, self.req.released, self.req.held), (1, 1, False))
                user32.KillTimer.assert_any_call(42, sleep_watcher.TIMER_IDLE_CHECK_ID)
                user32.UnregisterHotKey.assert_called_once_with(None, sleep_watcher.HOTKEY_SLEEP_ID)
                wtsapi32.WTSUnRegisterSessionNotification.assert_called_once_with(42)
                user32.UnregisterPowerSettingNotification.assert_called_once_with(44)
                user32.DestroyWindow.assert_called_once_with(42)
                self.assertEqual(user32.UnregisterClassW.call_count, 2)
                self.assertEqual(self.watcher._hwnd, 0)
                self.assertFalse(self.watcher._idle_timer_active)

    def test_power_request_close_clears_both_requests_and_closes_handle_once(self):
        kernel = Mock()
        kernel.PowerCreateRequest.return_value = 21
        kernel.PowerSetRequest.return_value = True
        request = WindowsPowerRequest()
        with patch.object(request, "_kernel32", return_value=kernel):
            self.assertTrue(request.acquire())
            self.assertTrue(request.acquire())
            request.close()
            request.close()
        self.assertFalse(request.held)
        self.assertEqual(kernel.PowerSetRequest.call_args_list, [call(21, 0), call(21, 1)])
        self.assertEqual(kernel.PowerClearRequest.call_args_list, [call(21, 0), call(21, 1)])
        kernel.CloseHandle.assert_called_once_with(21)


if __name__ == "__main__":
    unittest.main()
