"""Engine loop against simulated devices that run in real time. Nothing touches real audio hardware."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock
import threading
import time
import unittest

import numpy as np

from loud.dsp import db_to_lin
from loud.engine import Engine, _Ring, _boost_thread_priority
from loud.dense import loudcore
from loud import wasapi

RATE = 48000


class FakeCapture:
    """Delivers 10 ms packets of a sine on the wall clock, optionally with a silent gap (no packets)."""

    def __init__(self, amp=0.5, silent_from=None, silent_until=None):
        self.rate = RATE
        self.amp, self.silent_from, self.silent_until = amp, silent_from, silent_until
        self._t0 = time.monotonic()
        self._delivered = 0
        self.closed = False

    def read(self):
        elapsed = time.monotonic() - self._t0
        due = int(elapsed * RATE) - self._delivered
        if due < RATE // 100:
            return np.zeros((0, 2), dtype=np.float32)
        t = (np.arange(due) + self._delivered) / RATE
        self._delivered += due
        if self.silent_from is not None and self.silent_from <= elapsed < self.silent_until:
            return np.zeros((0, 2), dtype=np.float32)
        mono = (self.amp * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        return np.stack([mono, mono], axis=1)

    def close(self):
        self.closed = True


class FakeRender:
    """A device that drains its queue at real-time speed and records everything written to it."""

    buffer_frames = int(RATE * 0.04)
    period_frames = int(RATE * 0.01)

    def __init__(self):
        self._lock = threading.Lock()
        self._queued = 0.0
        self._last = time.monotonic()
        self.written = []
        self.underruns = 0
        self.started = False
        self.closed = False

    def describe(self):
        return "fake output"

    def _drain(self):
        now = time.monotonic()
        if self.started:
            self._queued -= (now - self._last) * RATE
            if self._queued < 0:
                self.underruns += 1
                self._queued = 0.0
        self._last = now

    def prefill(self, frames):
        self._queued, self.started, self._last = float(frames), True, time.monotonic()

    def queued(self):
        self._drain()
        return int(self._queued)

    def free(self):
        self._drain()
        return self.buffer_frames - int(self._queued)

    def write(self, pcm):
        block = np.frombuffer(pcm, dtype=np.float32).reshape(-1, 2)
        self._drain()
        self._queued += len(block)
        self.written.append(block.copy())

    def close(self):
        self.closed = True


def run_engine(capture, render, gain_db, seconds, dense=False):
    engine = Engine("src", "out", open_devices=lambda s, o: (capture, render), dense=dense)
    engine.gain_db = gain_db
    engine.start()
    time.sleep(seconds)
    engine.stop()
    return engine


class ThreadResourceTests(unittest.TestCase):
    def test_priority_and_timer_are_released_on_errors(self):
        libs = Mock()
        libs.winmm.timeBeginPeriod.return_value = 0
        libs.avrt.AvSetMmThreadCharacteristicsW.return_value = 2**40
        with self.assertRaises(RuntimeError), ExitStack() as cleanup:
            _boost_thread_priority(cleanup, libs)
            raise RuntimeError("device disconnected")
        libs.winmm.timeEndPeriod.assert_called_once_with(1)
        handle = libs.avrt.AvRevertMmThreadCharacteristics.call_args.args[0]
        self.assertEqual(handle.value, 2**40)

    def test_com_reference_is_taken_once_and_released_only_if_owned(self):
        for result in (0, 1, -2147417850):
            api, state = Mock(), SimpleNamespace()
            api.CoInitializeEx.return_value = result
            for _ in range(10):
                wasapi.init_com(api, state)
            api.CoInitializeEx.assert_called_once()
            wasapi.release_com(api, state)
            wasapi.release_com(api, state)
            self.assertEqual(api.CoUninitialize.call_count, int(result >= 0))

    def test_timed_out_open_never_starts_output(self):
        cap, ren = FakeCapture(), FakeRender()
        gate = threading.Event()
        def blocked(_src, _out):
            gate.wait(1)
            return cap, ren
        engine = Engine("src", "out", open_devices=blocked)
        with self.assertRaises(wasapi.WasapiError):
            engine.start(timeout=0.01)
        gate.set()
        engine.stop()
        self.assertFalse(ren.started)
        self.assertTrue(cap.closed and ren.closed)


class BufferTests(unittest.TestCase):
    def test_idle_polling_reserves_time_to_refill_and_resume(self):
        # A fake render clock drains even during silence. Occasional scheduling
        # delays should not starve it when playback resumes.
        elapsed, queued, calls, underruns, first = 0, 1200, 0, 0, None
        packets = 0

        def wait(seconds):
            nonlocal elapsed, queued, calls, underruns
            calls += 1
            frames = round(seconds * RATE) + (72 if calls % 9 == 0 else 0)
            elapsed += frames
            queued -= frames
            if queued < 0:
                underruns += 1
                queued = 0
            if elapsed >= RATE * 2:
                engine._stop.set()

        def capture():
            nonlocal packets
            if elapsed >= RATE + packets * 480:
                packets += 1
                return np.full((480, 2), 0.125, dtype="f")
            return b""

        def write(pcm):
            nonlocal queued, first
            if first is None and any(pcm):
                first = elapsed + queued
            queued += len(pcm) // 8
            self.assertLessEqual(queued, 1200)

        engine = Engine("input", "output", clock=lambda: elapsed / RATE, sleep=wait)
        processor, _ = loudcore.create(RATE, 0)
        render = SimpleNamespace(period_frames=480, queued=lambda: queued, write=write)
        engine._stream(SimpleNamespace(read=capture), render, _Ring(), processor, RATE, 1200, 288, 576)
        self.assertEqual(underruns, 0)
        self.assertLess(first - RATE, RATE * 0.045)
        self.assertLess(calls, 660)

    def test_backlog_splice_is_continuous_even_between_packets(self):
        ring = _Ring()
        ring.push(np.ones((1000, 2), dtype="f"))
        ring.push(-np.ones((2000, 2), dtype="f"))
        ring.trim_to(1800, 192)
        self.assertEqual(ring.frames, 1800)
        data = np.frombuffer(ring.take(1800), "f").reshape(-1, 2)
        self.assertEqual(data[0, 0], 1)
        self.assertEqual(data[191, 1], -1)
        self.assertLess(np.abs(np.diff(data[:,0])).max(), 0.017)

    def test_a_short_packet_is_not_left_in_the_ring(self):
        clock = [0.0]
        ring = _Ring()
        def step(dt):
            clock[0] += dt
            if clock[0] >= 0.1:
                engine._stop.set()
        engine = Engine("input", "output", clock=lambda:clock[0], sleep=step)
        capture, render = Mock(), Mock()
        render.period_frames = 480
        render.queued.return_value = 120
        chunks = iter([bytes(8*240)])
        capture.read.side_effect = lambda: next(chunks, b"")
        processor, _ = loudcore.create(RATE)
        engine._stream(capture, render, ring, processor, RATE, 1200, 288, 576)
        self.assertEqual(ring.frames, 0)
        self.assertEqual(len(render.write.call_args_list[0].args[0]), 8*240)


class DeviceCleanupTests(unittest.TestCase):
    def test_partial_open_releases_interfaces_on_all_paths(self):
        for kind in (wasapi.SharedRender, wasapi.LoopbackCapture, wasapi.ExclusiveRender):
            enum = Mock()
            clients = []
            def activate(_enum, _ident):
                client = Mock()
                client.get_mix_format.side_effect = OSError("removed")
                client.get_device_period.side_effect = OSError("removed")
                clients.append(client)
                return client
            args = ("fake",) if kind is wasapi.LoopbackCapture else ("fake", RATE)
            with self.assertRaises((OSError, wasapi.WasapiError)):
                kind(*args, create=lambda:enum, activate=activate, init=lambda:None)
            enum.release.assert_called_once()
            self.assertTrue(clients)
            for client in clients:
                client.release.assert_called_once()

    def test_shared_stream_failure_after_activation(self):
        client, enum = Mock(), Mock()
        client.initialize.side_effect = OSError("device busy")
        with self.assertRaises(wasapi.WasapiError):
            wasapi.SharedRender("fake", RATE, create=lambda:enum,
                                activate=lambda *_:client, init=lambda:None)
        client.release.assert_called_once()
        enum.release.assert_called_once()


class EngineTests(unittest.TestCase):
    def test_streams_audio_limited_and_without_underruns(self):
        cap, ren = FakeCapture(amp=0.5), FakeRender()
        engine = run_engine(cap, ren, gain_db=18.0, seconds=1.5)
        self.assertIsNone(engine.error)
        out = np.concatenate(ren.written)
        self.assertGreater(len(out), RATE)                      # about 1.5 s of audio flowed
        self.assertLessEqual(np.abs(out).max(), db_to_lin(-0.3) + 1e-6)
        self.assertGreater(np.abs(out[RATE:]).max(), 0.9)       # boosted well above the 0.5 input
        self.assertLessEqual(ren.underruns, 1)
        self.assertTrue(cap.closed and ren.closed)

    def test_fades_in_instead_of_starting_at_full_level(self):
        cap, ren = FakeCapture(amp=0.5), FakeRender()
        run_engine(cap, ren, gain_db=12.0, seconds=1.0)
        out = np.concatenate(ren.written)
        self.assertLess(np.abs(out[:RATE // 50]).max(), 0.05)   # first 20 ms nearly silent

    def test_recovers_after_capture_goes_silent(self):
        cap, ren = FakeCapture(amp=0.5, silent_from=0.4, silent_until=0.9), FakeRender()
        engine = run_engine(cap, ren, gain_db=6.0, seconds=1.8)
        self.assertIsNone(engine.error)
        out = np.concatenate(ren.written)
        self.assertGreater(np.abs(out[-RATE // 4:]).max(), 0.1)  # audio is flowing again at the end

    def test_stop_fades_out(self):
        cap, ren = FakeCapture(amp=0.5), FakeRender()
        run_engine(cap, ren, gain_db=12.0, seconds=1.5)
        out = np.concatenate(ren.written)
        self.assertLess(np.abs(out[-RATE // 100:]).max(), 0.05)  # ends near silence, no click

    def test_dense_mode_is_louder_than_clean_but_never_clips(self):
        def measure(dense):
            render = FakeRender()
            run_engine(FakeCapture(amp=0.05), render, 0.0, 2.0, dense=dense)
            out = np.concatenate(render.written)
            return float(np.sqrt(np.mean(out[RATE:] ** 2))), float(np.abs(out).max())

        clean_rms, _ = measure(False)
        dense_rms, dense_peak = measure(True)
        self.assertGreater(dense_rms, clean_rms * 1.5)
        self.assertLessEqual(dense_peak, db_to_lin(-0.3) + 1e-6)

    def test_max_mode_reaches_the_processor(self):
        def measure(loudest):
            render = FakeRender()
            engine = Engine("src", "out", open_devices=lambda s, o: (FakeCapture(amp=0.05), render), dense=True)
            engine.loudest, engine.gain_db = loudest, 6.0
            engine.start()
            time.sleep(1.0)
            engine.stop()
            self.assertEqual("Max" in engine.info, loudest)
            return np.concatenate(render.written)

        dense, loudest = measure(False), measure(True)
        self.assertLessEqual(np.abs(loudest).max(), db_to_lin(-0.3) + 1e-6)
        start = [int(np.argmax(np.abs(y).max(axis=1) > 1e-3)) for y in (dense, loudest)]
        self.assertGreater(start[1], start[0] + RATE // 50)      # the late path was used

    def test_open_failure_is_reported(self):
        def boom(s, o):
            raise OSError("device gone")
        engine = Engine("src", "out", open_devices=boom)
        with self.assertRaises(Exception):
            engine.start()

    def test_unexpected_crash_surfaces_a_message_instead_of_dying_silently(self):
        def boom(s, o):
            raise ValueError("something odd")
        engine = Engine("src", "out", open_devices=boom)
        with self.assertRaises(Exception) as ctx:
            engine.start()
        self.assertIn("unexpected error", str(ctx.exception))
        self.assertIn("something odd", str(ctx.exception))


class MetersTests(unittest.TestCase):
    def test_wave_columns_show_loudness_on_a_db_scale_and_mark_real_limiting(self):
        from loud.engine import Meters, WAVE_COLUMNS, WAVE_SECONDS
        m = Meters(rate=RATE)
        col = int(RATE * WAVE_SECONDS / WAVE_COLUMNS)
        m.feed((0.5 ** 2) * 2 * col, col, 0.2)          # RMS 0.5 = -6 dBFS, limiter barely working
        m.feed(0.0, col, 0.0)                           # silence
        m.feed((1.0 ** 2) * 2 * col, col, 3.0)          # full scale, limiter holding 3 dB
        (a, held_a), (b, held_b), (c, held_c) = m.wave()
        self.assertAlmostEqual(a, 30 / 36, places=2)
        self.assertEqual(b, 0.0)
        self.assertEqual(c, 1.0)
        self.assertEqual((held_a, held_b, held_c), (False, False, True))

    def test_irregular_packets_keep_six_second_time_axis(self):
        from loud.engine import Meters, WAVE_COLUMNS
        for size in (120, 480, 960, 1024, 1920):
            meter = Meters(rate=RATE)
            for i in range(0, 6*RATE, size):
                frames = min(size, 6*RATE-i)
                meter.feed(0.5*frames, frames, 0)
            self.assertEqual(len(meter.wave()), WAVE_COLUMNS)
            self.assertEqual(meter.wave()[0][0], meter.wave()[-1][0])

    def test_wave_keeps_only_the_last_columns(self):
        from loud.engine import Meters, WAVE_COLUMNS
        m = Meters(rate=RATE)
        for _ in range(WAVE_COLUMNS * 2):
            m.feed(1.0, RATE, 0.0)
        self.assertEqual(len(m.wave()), WAVE_COLUMNS)

    def test_running_engine_fills_the_wave_and_flags_limiting(self):
        render = FakeRender()
        engine = run_engine(FakeCapture(amp=0.5), render, 24.0, 2.0)
        wave = engine.meters.wave()
        self.assertGreater(len(wave), 30)
        self.assertTrue(any(held for _, held in wave))
        self.assertTrue(all(0.0 <= level <= 1.0 for level, _ in wave))

if __name__ == "__main__":
    unittest.main()
