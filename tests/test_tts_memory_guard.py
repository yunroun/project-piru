import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from core.tts_gpu_guard import GPUSnapshot, TTSGPUGuard


class TTSMemoryGuardTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="piru-test-memory-guard-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.ram = Mock(return_value=(15600, 1900))
        self.online = Mock(return_value=True)
        self.start = Mock(return_value=True)
        self.stop = Mock(return_value=True)
        self.busy = Mock(return_value=False)
        self.gpu = Mock(return_value=GPUSnapshot(available=True, total_mb=6144, free_mb=5000))
        self.guard = TTSGPUGuard(
            manual_stop_flag=root / "stop", pid_file=root / "qwen.pid", sampler=self.gpu,
            is_online_fn=self.online, start_fn=self.start, stop_fn=self.stop, is_installed_fn=lambda: True,
            memory_sampler=self.ram, is_busy_fn=self.busy,
        )

    def test_pressure_waits_for_speech_and_requires_stable_recovery(self):
        self.busy.return_value = True
        self.assertEqual(self.guard.tick_once(0), "busy_watching")
        self.assertEqual(self.guard.tick_once(5), "waiting_for_speech")
        self.stop.assert_not_called()
        self.gpu.assert_not_called()
        self.busy.return_value = False
        self.assertEqual(self.guard.tick_once(10), "auto_pause")
        self.stop.assert_called_once()
        self.online.return_value = False
        self.ram.return_value = (15600, 3700)
        self.assertEqual(self.guard.tick_once(15), "paused_busy")
        self.ram.return_value = (15600, 4700)
        self.assertEqual(self.guard.tick_once(20), "waiting_resume")
        self.assertEqual(self.guard.tick_once(39), "waiting_resume")
        self.start.assert_not_called()
        self.assertEqual(self.guard.tick_once(40), "auto_resume")
        self.start.assert_called_once()

    def test_start_stays_deferred_when_ram_below_recovery_threshold(self):
        self.online.return_value = False
        self.ram.return_value = (15600, 2900)
        self.assertEqual(self.guard.tick_once(0), "deferred_start")
        self.start.assert_not_called()
        self.assertEqual(self.guard.get_status()["memory"]["available_mb"], 2900)

    def test_failed_stop_is_not_reported_as_pause_and_flag_is_respected(self):
        self.stop.return_value = False
        self.assertEqual(self.guard.tick_once(0), "busy_watching")
        self.assertEqual(self.guard.tick_once(5), "stop_failed")
        self.assertFalse(self.guard.auto_paused)
        self.guard.manual_stop_flag.touch()
        self.assertEqual(self.guard.tick_once(10), "manual_stopped")
        self.start.assert_not_called()
