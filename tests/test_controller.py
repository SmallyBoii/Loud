"""The window's logic, driven with fake devices, engine, routing and clock. No audio, no Windows calls."""
import unittest

from loud.controller import Controller, Deps, short_name
from loud.spotify import SpotifyState

SPK, MON, CABLE = "spk", "mon", "cable"
DEVICES = [(SPK, "Speakers (Realtek Audio)"), (MON, "2 - Desk Monitor (AMD High Definition Audio Device)")]


class FakeMeters:
    def __init__(self):
        self.in_peak = 0.5

    def take(self):
        return self.in_peak, 0.5, 0.0

    def wave(self):
        return [(0.5, False), (1.0, True)]


class FakeEngine:
    fail_next = []

    def __init__(self, source, output, exclusive, dense):
        self.source_id, self.output_id, self.exclusive, self.dense = source, output, exclusive, dense
        self.gain_db = 0.0
        self.running = False
        self.error = None
        self.info = "fake"
        self.meters = FakeMeters()

    def start(self):
        if FakeEngine.fail_next:
            raise RuntimeError(FakeEngine.fail_next.pop(0))
        self.running = True

    def stop(self):
        self.running = False


class FakeKeeper:
    def __init__(self):
        self.source = None
        self.engaged = []
        self.owed = False
        self.spotify_open = True

    def engage(self, source):
        self.source = source
        self.engaged.append(source)
        self.owed = True
        return self.spotify_open

    def tick(self, pids=None):
        self.scanned = pids
        return True

    def release(self):
        self.source = None
        if self.spotify_open:
            self.owed = False
        return not self.owed

    def restore_pending(self):
        if self.spotify_open:
            self.owed = False
        return not self.owed

    @property
    def restore_owed(self):
        return self.source is None and self.owed


class World:
    def __init__(self, devices=DEVICES, default=SPK, settings=None, keeper=True):
        self.devices = list(devices)
        self.default = default
        # The user has already chosen the monitor as the silent output, unless a test says otherwise.
        self.settings = {"source": MON, "source_name": DEVICES[1][1], **(settings or {})}
        self.saved = []
        self.engines = []
        self.now = 100.0
        self.spotify = SpotifyState(running=True)
        self.keeper = FakeKeeper() if keeper else None
        self.volume = {SPK: 1.0}
        FakeEngine.fail_next = []

    def make_engine(self, *args):
        e = FakeEngine(*args)
        self.engines.append(e)
        return e

    def deps(self):
        return Deps(list_devices=lambda: self.devices, default_output=lambda: self.default,
                    make_engine=self.make_engine, spotify_state=lambda ids: self.spotify,
                    load_settings=lambda: dict(self.settings), save_settings=self._save, keeper=self.keeper,
                    get_volume=lambda i: self.volume.get(i), set_volume=self.volume.__setitem__,
                    clock=lambda: self.now)

    def _save(self, s):
        self.settings = dict(s)
        self.saved.append(dict(s))

    def controller(self):
        return Controller(self.deps())


class ControllerTests(unittest.TestCase):
    def test_finish_and_motion_persist_without_restarting_audio(self):
        from loud.controller import FINISHES
        w = World()
        c = w.controller()
        c.start()
        self.assertEqual(c.snapshot()["finish"], "black-cherry")
        for finish in FINISHES:
            c.set_finish(finish)
            self.assertEqual(w.settings["finish"], finish)
        c.set_motion("off")
        self.assertEqual(len(w.engines), 1)
        c.stop()
        another = World(settings=w.settings).controller()
        self.assertEqual(another.snapshot()["finish"], "system")
        self.assertEqual(another.snapshot()["motion"], "off")

    def test_invalid_finish_and_post_close_actions_are_ignored(self):
        for bad in (None, [], {}, "unknown", "<script>"):
            c = World(settings={"finish":bad}).controller()
            self.assertEqual(c.finish, "black-cherry")
            c.set_finish("orchid")
            c.set_finish(bad)
            c.close()
            c.set_finish("patina")
            c.set_motion("off")
            self.assertEqual(c.finish, "orchid")
            self.assertEqual(c.motion, "system")

    def test_motion_only_accepts_named_options(self):
        c = World(settings={"motion":True}).controller()
        self.assertEqual(c.motion, "system")
        for choice in ("on", "off", "system"):
            c.set_motion(choice)
            c.set_motion("unknown")
            self.assertEqual(c.snapshot()["motion"], choice)

    def test_live_peaks_and_optional_history(self):
        c = World().controller()
        c.start()
        c.engine.meters.take = lambda: (0.25, 0.75, 2.5)
        s = c.snapshot(False)
        self.assertEqual((s["in_peak"], s["out_peak"], s["reduction"]), (0.25, 0.75, 2.5))
        self.assertFalse(s["wave"])
        self.assertTrue(c.snapshot(True)["wave"])
        c.stop()
        s = c.snapshot()
        self.assertEqual((s["in_peak"], s["out_peak"], s["reduction"]), (0, 0, 0))

    def test_playback_check_uses_one_process_snapshot_and_stops_at_source(self):
        from loud import spotify, wasapi
        w = World()
        c = w.controller()
        calls = []

        def scan(ids):
            return spotify.check(ids, lambda: calls.append("pids") or [12, 21],
                                 lambda dev: calls.append(dev) or [(21, wasapi.SESSION_ACTIVE)])

        c.d.spotify_state = scan
        c.start()
        c.tick()
        self.assertEqual(calls, ["pids", MON])
        self.assertEqual(w.keeper.scanned, (21, 12))

    def test_off_by_default_and_says_spotify_plays_normally(self):
        w = World()
        c = w.controller()
        snap = c.snapshot()
        self.assertEqual(snap["phase"], "off")
        self.assertEqual(snap["plays_on"], "Speakers (Realtek Audio)")
        self.assertEqual(snap["source"], MON)
        self.assertEqual(w.engines, [])

    def test_start_plays_on_default_listens_on_the_other_and_routes_spotify(self):
        w = World()
        c = w.controller()
        c.start()
        e = w.engines[-1]
        self.assertEqual((e.source_id, e.output_id), (MON, SPK))
        self.assertEqual(w.keeper.engaged, [MON])
        snap = c.snapshot()
        self.assertEqual(snap["headline"], "Boosting Spotify")
        self.assertEqual(snap["pill"], "Spotify sent to 2 - Desk Monitor")
        self.assertTrue(w.settings["autostart"])

    def test_stop_puts_spotify_back_and_clears_autostart(self):
        w = World()
        c = w.controller()
        c.start()
        self.assertTrue(c.stop())
        self.assertFalse(w.keeper.owed)
        self.assertFalse(w.settings["autostart"])
        self.assertFalse(w.engines[-1].running)

    def test_close_while_running_remembers_autostart_and_reports_owed_restore(self):
        w = World()
        c = w.controller()
        c.start()
        w.keeper.spotify_open = False
        self.assertTrue(c.close())                 # Spotify closed: the helper must finish the restore
        self.assertTrue(w.settings["autostart"])
        w2 = World(settings=w.settings)
        c2 = w2.controller()
        self.assertTrue(w2.engines and w2.engines[-1].running)
        self.assertEqual(c2.snapshot()["phase"], "boosting")

    def test_making_the_chosen_silent_output_the_default_asks_for_a_new_choice(self):
        w = World()
        c = w.controller()
        c.start()
        w.default = MON                             # you made the monitor your main output
        w.now += 2
        c.tick()
        self.assertIsNone(c.engine)                 # never swaps to the speakers by itself
        self.assertIsNone(w.keeper.source)          # Spotify was put back
        snap = c.snapshot()
        self.assertEqual((snap["phase"], snap["source_state"]), ("needs_choice", "is_output"))
        self.assertIn("2 - Desk Monitor", snap["pill"])

    def test_nothing_is_picked_until_the_user_chooses(self):
        w = World(devices=DEVICES + [(CABLE, "CABLE Input (VB-Audio Virtual Cable)")], settings={"source": None})
        c = w.controller()
        c.start()
        snap = c.snapshot()
        self.assertEqual(w.engines, [])
        self.assertIsNone(snap["source"])
        self.assertEqual((snap["phase"], snap["source_state"]), ("needs_choice", "choose"))
        self.assertEqual([o["id"] for o in snap["sources"]], [MON, CABLE])
        c.set_source(MON)
        w.now += 3
        c.tick()
        self.assertEqual(w.engines[-1].source_id, MON)
        self.assertEqual(w.settings["source"], MON)

    def test_chosen_output_unplugged_waits_for_it_and_never_picks_another(self):
        w = World(devices=DEVICES[:1] + [(CABLE, "CABLE Input (VB-Audio Virtual Cable)")], settings={"autostart": True})
        c = w.controller()
        self.assertEqual(w.engines, [])
        snap = c.snapshot()
        self.assertEqual((snap["phase"], snap["source_state"]), ("needs_choice", "missing"))
        self.assertEqual(snap["source_name"], DEVICES[1][1])
        self.assertIn("2 - Desk Monitor isn't connected", snap["pill"])
        w.devices = DEVICES[:1] + [("mon-new-id", DEVICES[1][1])]     # the monitor came back under a new id
        w.now += 3
        c.tick()
        self.assertEqual(w.engines[-1].source_id, "mon-new-id")
        self.assertEqual(w.settings["source"], "mon-new-id")

    def test_stopped_window_already_says_choose(self):
        snap = World(settings={"source": None}).controller().snapshot()
        self.assertEqual(snap["headline"], "Choose a silent input")

    def test_late_stop_blocks_a_second_engine_until_the_device_is_free(self):
        w = World()
        c = w.controller()
        c.start()
        first = w.engines[0]
        first.stop = lambda: None
        c.stop()
        self.assertFalse(w.keeper.owed)
        c.start()
        w.now += 3
        c.tick()
        self.assertEqual(len(w.engines), 1)
        first.running = False
        c.tick()
        self.assertEqual(len(w.engines), 2)
        self.assertTrue(c.engine.running)

    def test_device_loss_reconnects_after_a_pause(self):
        w = World()
        c = w.controller()
        c.start()
        w.engines[-1].running = False
        w.engines[-1].error = "the audio device was invalidated"
        c.tick()
        snap = c.snapshot()
        self.assertEqual(snap["phase"], "reconnecting")
        self.assertIn("invalidated", snap["pill"])
        count = len(w.engines)
        w.now += 0.5
        c.tick()
        self.assertEqual(len(w.engines), count)     # waits RETRY_S
        w.now += 2
        c.tick()
        self.assertEqual(len(w.engines), count + 1)
        self.assertEqual(c.snapshot()["phase"], "boosting")

    def test_start_failure_keeps_trying(self):
        w = World()
        FakeEngine.fail_next = ["exclusive mode is turned off"]
        c = w.controller()
        c.start()
        self.assertIsNone(c.engine)
        self.assertEqual(c.snapshot()["phase"], "reconnecting")
        w.now += 3
        c.tick()
        self.assertIsNotNone(c.engine)

    def test_one_output_only_asks_for_a_second_one(self):
        w = World(devices=DEVICES[:1], settings={"source": None})
        c = w.controller()
        c.start()
        snap = c.snapshot()
        self.assertEqual(snap["phase"], "needs_device")
        self.assertEqual(snap["source_state"], "none")
        self.assertEqual(w.engines, [])

    def test_gain_is_clamped_rounded_saved_and_sent_to_the_engine(self):
        w = World()
        c = w.controller()
        c.start()
        self.assertEqual(c.set_gain(9.26), 9.5)
        self.assertEqual(w.engines[-1].gain_db, 9.5)
        self.assertEqual(c.set_gain(99), 24.0)
        self.assertEqual(c.nudge(-1), 23.0)
        self.assertEqual(c.nudge(0), 0.0)
        self.assertEqual(w.settings["gain_db"], 0.0)

    def test_saved_gain_is_used_after_restart(self):
        w = World(settings={"gain_db": 7.5, "autostart": True})
        w.controller()
        self.assertEqual(w.engines[-1].gain_db, 7.5)

    def test_quiet_input_says_play_something(self):
        w = World()
        c = w.controller()
        c.start()
        w.engines[-1].meters.in_peak = 0.0
        c.snapshot()
        w.now += 3
        self.assertEqual(c.snapshot()["headline"], "Ready")

    def test_spotify_closed_while_running(self):
        w = World()
        c = w.controller()
        c.start()
        w.spotify = SpotifyState(running=False)
        w.now += 2
        c.tick()
        self.assertEqual(c.snapshot()["headline"], "Waiting for Spotify")

    def test_source_cannot_change_while_running(self):
        w = World(devices=DEVICES + [(CABLE, "CABLE Input (VB-Audio Virtual Cable)")])
        c = w.controller()
        c.start()
        c.set_source(CABLE)
        self.assertEqual(c.saved_source, MON)
        c.stop()
        c.set_source(CABLE)
        self.assertEqual(c.snapshot()["source"], CABLE)
        self.assertEqual(w.settings["source_name"], "CABLE Input (VB-Audio Virtual Cable)")

    def test_exclusive_reopens_the_devices(self):
        w = World()
        c = w.controller()
        c.start()
        c.set_exclusive(True)
        self.assertEqual(len(w.engines), 2)
        self.assertTrue(w.engines[-1].exclusive)

    def test_without_routing_support_it_still_runs_and_says_what_to_undo(self):
        w = World(keeper=False)
        c = w.controller()
        c.start()
        self.assertIn("Volume mixer", c.snapshot()["afterwards"])

    def test_windows_call_failures_never_crash(self):
        w = World()
        c = w.controller()

        def boom(*_):
            raise OSError("COM went away")
        c.d.get_volume = boom
        c.d.spotify_state = boom
        c.start()
        w.now += 2
        c.tick()
        self.assertIsNone(c.snapshot()["volume"])

    def test_tick_after_close_does_not_restart_or_reroute(self):
        # Bug found by running Loud.exe: the 10 Hz tick ran after close() and routed Spotify again.
        w = World()
        c = w.controller()
        c.start()
        c.close()
        engaged, engines = list(w.keeper.engaged), len(w.engines)
        w.now += 5
        c.tick()
        c.start()
        self.assertEqual(len(w.engines), engines)
        self.assertEqual(w.keeper.engaged, engaged)
        self.assertFalse(w.keeper.owed)
        self.assertTrue(w.settings["autostart"])     # still opens running next time

    def test_dense_mode_is_sent_to_the_engine_and_remembered(self):
        w = World()
        c = w.controller()
        c.start()
        c.set_dense(True)
        self.assertTrue(w.engines[-1].dense)
        self.assertTrue(w.settings["dense"])
        w2 = World(settings=dict(w.settings, autostart=True))
        w2.controller()
        self.assertTrue(w2.engines[-1].dense)

    def test_max_mode_replaces_dense_and_is_remembered(self):
        w = World()
        c = w.controller()
        c.start()
        c.set_dense(True)
        c.set_max(True)
        self.assertEqual((w.engines[-1].dense, w.engines[-1].loudest), (False, True))
        self.assertEqual((w.settings["dense"], w.settings["max"]), (False, True))
        w2 = World(settings=dict(w.settings, autostart=True))
        c2 = w2.controller()
        self.assertTrue(w2.engines[-1].loudest)
        self.assertTrue(c2.snapshot()["max"])
        c2.set_dense(True)
        self.assertEqual((w2.engines[-1].dense, w2.engines[-1].loudest), (True, False))
        c2.set_dense(False)
        self.assertEqual((c2.dense, c2.loudest), (False, False))

    def test_device_loss_restores_music_while_reconnecting(self):
        w = World()
        c = w.controller()
        c.start()
        c.engine.running = False
        c.tick()
        self.assertFalse(w.keeper.owed)
        w.now += 3
        c.tick()
        self.assertEqual(w.keeper.source, MON)

    def test_virtual_default_does_not_restart_the_engine_every_second(self):
        w = World(devices=DEVICES + [(CABLE, "Virtual Cable")], default=CABLE)
        c = w.controller()
        c.start()
        for _ in range(10):
            w.now += 1
            c.tick()
        self.assertEqual(len(w.engines), 1)
        self.assertEqual(c.engine.output_id, SPK)

    def test_failed_exclusive_reopen_does_not_trap_spotify(self):
        w = World()
        c = w.controller()
        c.start()
        FakeEngine.fail_next = ["busy"]
        c.set_exclusive(True)
        self.assertFalse(w.keeper.owed)
        self.assertEqual(c.snapshot()["phase"], "reconnecting")

    def test_bypass_is_identified(self):
        w = World()
        c = w.controller()
        c.start()
        w.spotify.playing_on = SPK
        c.tick()
        self.assertEqual(c.snapshot()["pill_level"], "warn")
        self.assertIn("Volume mixer", c.snapshot()["pill"])

    def test_invalid_settings_cannot_raise_volume_or_start_playback(self):
        for gain in ("bad", [], {}, None, True, 27, float("nan"), float("inf")):
            c = World(settings={"gain_db":gain, "source":[], "dense":"no",
                                "window":[None]*4, "autostart":True}).controller()
            self.assertIsNone(c.engine)
            self.assertEqual(c.gain_db, 0)
            self.assertFalse(c.dense)
            self.assertIsNone(c.window)
            self.assertIsNone(c.saved_source)

    def test_idle_snapshot_limits_windows_calls(self):
        w = World()
        c = w.controller()
        calls = []
        c.d.get_volume = lambda ident: calls.append(ident) or 0.5
        c.d.spotify_state = lambda ids: calls.append("scan")
        for i in range(150):
            w.now = i/15
            c.tick()
            c.snapshot()
        self.assertNotIn("scan", calls)
        self.assertLessEqual(len(calls), 25)
        c.max_volume()
        c.snapshot()
        self.assertEqual(calls[-1], SPK)

    def test_duplicate_actions_and_late_keys_do_not_overwrite_preferences(self):
        w = World()
        c = w.controller()
        c.start()
        c.set_gain(6)
        c.set_gain(6)
        c.set_exclusive(False)
        c.close()
        c.nudge(1)
        c.stop()
        self.assertEqual(len(w.engines), 1)
        self.assertEqual(len(w.saved), 2)
        self.assertEqual(w.settings["gain_db"], 6)
        self.assertTrue(w.settings["autostart"])

    def test_short_name(self):
        self.assertEqual(short_name("2 - Desk Monitor (AMD High Definition Audio Device)"), "2 - Desk Monitor")
        self.assertEqual(short_name("Speakers"), "Speakers")


if __name__ == "__main__":
    unittest.main()
