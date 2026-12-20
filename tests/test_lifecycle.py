"""Shutdown handoff, settings and hot-path regressions. No windows or audio."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from loud.helper import wait_and_restore
from loud.webapp import SettingsWriter, _finish, load_settings, save_settings, spawn_restore_helper


class LifecycleTests(unittest.TestCase):
    def test_initial_deck_fits_scaled_desktop_and_remembers_valid_position(self):
        from loud.webapp import window_geometry
        screen = {0:1920, 1:1080, 76:0, 77:0, 78:1920, 79:1080}
        for dpi in (96,120,144,168,192):
            rect, minimum = window_geometry(None, screen.get, dpi)
            self.assertEqual(rect[:2], (None, None))
            self.assertLessEqual(rect[3] * dpi / 96, 865)
            self.assertLessEqual(minimum[1], rect[3])
            self.assertLessEqual(minimum[0], rect[2])
            self.assertEqual(window_geometry([5000,0,900,550], screen.get, dpi)[0], rect)
        saved = [50,70,920,575]
        self.assertEqual(window_geometry(saved, screen.get, 96)[0], tuple(saved))

    def test_deck_has_all_theme_choices_and_no_external_page_assets(self):
        from loud.webapp import page_content, ui_file
        from loud.controller import FINISHES
        page = page_content(ui_file())
        self.assertIn("pywebviewready", page)
        for key in FINISHES:
            self.assertIn(key, page)
        self.assertNotIn("/* deck.", page)
        self.assertNotIn("<script src=", page)
        self.assertNotIn("<link ", page)

    def test_one_file_helper_has_its_own_lifetime(self):
        calls = []
        def start(args, **kw):
            calls.append((args,kw))
        env = {"LOCAL_TEST": "1"}
        spawn_restore_helper(start, env)
        args, kw = calls.pop()
        self.assertIn("--restore-route", args)
        self.assertEqual(kw["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertNotIn("PYINSTALLER_RESET_ENVIRONMENT", env)

    def test_only_start_helper_after_app_mutex_is_gone(self):
        for pending in (False, True):
            order = []
            worker = SimpleNamespace(shutdown=lambda: order.append("close") or pending)
            _finish(worker, "release", order.append, lambda: order.append("helper"))
            self.assertEqual(order, ["close", "release"] + (["helper"] if pending else []))

    def test_restore_survives_temporary_device_failure(self):
        keeper = Mock()
        keeper.restore_pending.side_effect = [OSError("busy"), False, True]
        sleeps = []
        self.assertEqual(wait_and_restore(keeper, lambda: False, sleeps.append), "restored")
        self.assertEqual(len(sleeps), 2)

    def test_slider_burst_only_persists_last_value(self):
        writes = []
        now = [0]
        writer = SettingsWriter(lambda x: writes.append(x) or True, lambda: now[0])
        for i in range(90):
            writer.queue({"gain_db": -24+i/2})
            writer.flush()
        self.assertFalse(writes)
        now[0] = 0.35
        writer.flush()
        self.assertEqual(writes, [{"gain_db": 20.5}])
        writer.queue({"gain_db": 1})
        writer.flush(force=True)
        self.assertEqual(writes[-1], {"gain_db": 1})

    def test_stop_overrides_pending_slider_writes_immediately(self):
        sink = Mock(return_value=True)
        writer = SettingsWriter(sink, lambda: 0)
        writer.queue({"autostart":True, "gain_db":0})
        writer.queue({"autostart":True, "gain_db":2})
        writer.queue({"autostart":False, "gain_db":2})
        self.assertEqual(sink.call_count, 2)
        sink.assert_called_with({"autostart":False, "gain_db":2})
        self.assertIsNone(writer.pending)

    def test_failed_write_retries_with_latest_value(self):
        sink = Mock(side_effect=[False, True])
        now = [0]
        writer = SettingsWriter(sink, lambda: now[0])
        writer.queue({"gain_db": 5})
        now[0] += 0.5
        writer.flush()
        writer.queue({"gain_db": 3})
        writer.flush()
        self.assertEqual(sink.call_count, 1)
        now[0] += 2
        writer.flush()
        self.assertIsNone(writer.pending)
        sink.assert_called_with({"gain_db": 3})

    def test_partial_json_does_not_replace_valid_preferences(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "prefs.json")
            self.assertTrue(save_settings({"gain_db": 4}, path))
            self.assertFalse(save_settings({"gain_db": float("inf")}, path))
            self.assertEqual(load_settings(path), {"gain_db": 4})
            with open(path, "w") as f:
                f.write("[" * 2000)
            self.assertEqual(load_settings(path), {})
