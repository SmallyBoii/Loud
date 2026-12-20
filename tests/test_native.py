"""Only generated buffers, including format, meter and stream-state checks."""
import unittest

import numpy as np

from loud.dense import loudcore as core
from loud.engine import _Ring
from loud.wasapi import LoopbackCapture, ExclusiveRender, SharedRender
from build.native import loudcore as portable
from test_dense import RATE, loud_master, rms_db, thd, tone

CEILING = 10 ** (-0.3 / 20)


def process(x, db=12, dense=True, rate=RATE, block=480):
    state, _ = core.create(rate, 0.001)
    data = b"".join(core.process(state, x[i:i+block], db, dense)[0]
                    for i in range(0, len(x), block))
    return np.frombuffer(data, np.float32).reshape(-1, 2)


class NativeTests(unittest.TestCase):
    def test_ceiling_and_packets_at_every_rate(self):
        for rate in (8000, 44100, 48000, 96000, 192000, 384000):
            x = np.random.default_rng(rate).normal(size=(rate, 2)).astype("f")
            x[rate//2] = [10, -10]
            one = process(x, 24, True, rate, rate)
            # Even the startup and gain ramps must survive irregular packets.
            p, delay = core.create(rate, 0.001)
            self.assertLess(delay / rate, 0.0055)
            first = core.process(p, x[:480], 24, True)[0]
            y = np.frombuffer(first + b"".join(core.process(p, b, 24, True)[0] for b in
                              np.split(x[480:], [1, 51, 994, 2048, 2051, 6631])), "f").reshape(-1, 2)
            self.assertLessEqual(np.abs(y).max(), CEILING + 1e-6)
            np.testing.assert_array_equal(y, process(x, 24, True, rate, 480))
            np.testing.assert_array_equal(y, one)
            self.assertLessEqual(np.abs(one).max(), CEILING + 1e-6)

    def test_clean_is_only_a_delay_at_unity(self):
        x = loud_master(1) * 0.25
        _, delay = core.create(RATE)
        y = process(x, 0, False)
        np.testing.assert_array_equal(y[480+delay:], x[480:-delay])

    def test_quiet_clean_samples_survive_and_do_not_leak_into_dense_silence(self):
        x = tone(440, 1e-8, 1)
        for module in (portable, core):
            p, delay = module.create(RATE, 0)
            samples = module.process(p, x, 0, False)[0]
            y = np.frombuffer(samples, "f").reshape(-1, 2)
            np.testing.assert_array_equal(y[480+delay:], x[480:-delay])
            silent = module.process(p, bytes(8 * RATE), 0, True)[0]
            self.assertEqual(silent[-RATE:], bytes(RATE))

    def test_bass_and_midrange(self):
        for f, limit in [(20, 0.25), (40, 0.08), (80, 0.02), (1000, 0.01)]:
            y = process(tone(f, 0.5, 2))[RATE:]
            self.assertLess(thd(y, f), limit)
            self.assertGreater(rms_db(y), -3.7)

    def test_interpolated_peaks_on_music_and_offset_tone(self):
        # Independent, longer reconstruction filter at 4x sample rate.
        def estimated_peak(y):
            peak = np.max(np.abs(y))
            for phase in (0.25, 0.5, 0.75):
                kernel = np.sinc(np.arange(-32, 33) + phase) * np.kaiser(65, 10)
                estimate = np.convolve(y, kernel / kernel.sum(), mode="valid")
                peak = max(peak, np.max(np.abs(estimate)))
            return 20 * np.log10(peak)

        # At a quarter of the sample rate the peaks can fall exactly
        # between samples, hiding 3 dB of overshoot from a sample meter.
        shifted = np.tile(np.array([[0.5, -0.5], [0.5, -0.5],
                                    [-0.5, 0.5], [-0.5, 0.5]], "f"), (RATE // 2, 1))
        for dense in (False, True):
            y = process(shifted, 12, dense)[RATE:, 0]
            self.assertLess(estimated_peak(y), 0.1)
            self.assertGreater(rms_db(y), -3.8)
            for seed in (3, 5, 12, 19):
                y = process(loud_master(seed=seed), 12, dense)[RATE:, 0]
                self.assertLess(estimated_peak(y), 0.7)

    def test_dense_average_and_headroom(self):
        for seed in (3, 5, 12):
            x = loud_master(seed=seed)
            for db in (0, 12, 24):
                y = process(x, db)[RATE:]
                self.assertLessEqual(np.max(np.abs(y)), CEILING + 1e-6)
                if seed == 3:
                    self.assertGreater(rms_db(y), -8.8)
                clean = process(x, db, False)[RATE:]
                self.assertGreater(rms_db(y)-rms_db(clean), 3 if db == 0 else -0.5)
            quiet = x*0.05
            self.assertGreater(rms_db(process(quiet, 0)[RATE:])-rms_db(quiet[RATE:]), 11)

    def test_silence_after_repeated_mode_changes_has_no_filter_drift(self):
        p, _ = core.create(RATE, 0)
        x = loud_master(2)
        for i in range(0, len(x), 480):
            core.process(p, x[i:i+480], 18, (i//9600)%2)
        pcm = core.process(p, bytes(8 * RATE), 12, True)[0]
        self.assertLess(np.abs(np.frombuffer(pcm, "f")[-RATE:]).max(), 1e-7)

    def test_steady_chords_do_not_modulate_the_limiter_every_cycle(self):
        # Energy away from the original FFT bins includes harmonics and
        # intermodulation. Whole-second, integer-frequency fixtures avoid leakage.
        for f, g in [(60, 7000), (1000, 1050), (997, 3401)]:
            x = tone(f, 0.6, 3) + tone(g, 0.15, 3)
            for dense in (False, True):
                y = process(x, 12, dense)[-RATE:, 0]
                power = np.abs(np.fft.rfft(y.astype(float)))**2
                total = power.sum()
                power[[f, g]] = 0
                self.assertLess(100*np.sqrt(power.sum()/total), 0.2)
                self.assertGreater(rms_db(y), -6.5)

    def test_sustained_complex_chord_keeps_its_spectrum(self):
        freqs = [100, 181, 300, 480, 1000, 2120, 4505, 7999]
        x = sum(tone(f, 0.7 / len(freqs), 3) for f in freqs)
        for dense in (False, True):
            y = process(x, 12, dense)[-RATE:, 0]
            power = np.abs(np.fft.rfft(y.astype(float)))**2
            total = power.sum()
            power[freqs] = 0
            self.assertLess(100*np.sqrt(power.sum()/total), 0.2)
            self.assertGreater(rms_db(y), -11.2)

    def test_small_level_step_does_not_leave_the_limiter_stuck(self):
        x = np.concatenate([tone(440, 0.62, 2), tone(440, 0.44, 2)])
        for dense in (False, True):
            y = process(x, 12, dense)
            self.assertLess(abs(rms_db(y[RATE:2*RATE])-rms_db(y[3*RATE:])), 0.1)

    def test_recovery_after_a_loud_chord(self):
        x = np.concatenate([tone(440, 0.7, 1), tone(440, 0.003, 2)])
        for dense in (False, True):
            y = process(x, 12, dense)
            self.assertLess(abs(rms_db(y[2*RATE:])-rms_db(y[-RATE//4:])), 0.2)

    def test_mute_and_meters(self):
        p, _ = core.create(RATE)
        x = tone(440, 0.5, 2)
        buf, incoming, peak, lowest, energy = core.process(p, x, 24, True)
        y = np.frombuffer(buf, "f")
        self.assertLess(np.abs(y[:960]).max(), 0.01)
        self.assertAlmostEqual(incoming, 0.5, places=5)
        self.assertAlmostEqual(peak, np.abs(y).max(), places=6)
        self.assertLess(lowest, 0.5)
        self.assertAlmostEqual(energy / np.square(y, dtype=float).sum(), 1, places=5)
        for _ in range(10):
            buf = core.process(p, x[:480], 24, True, True)[0]
        self.assertEqual(buf, bytes(480*8))

    def test_nonfinite_cannot_poison_future_output(self):
        x = tone(200, 0.1, 1)
        x[2000:2010] = [np.inf, np.nan]
        y = process(x)
        self.assertTrue(np.isfinite(y).all())
        self.assertGreater(np.abs(y[-480:]).max(), 0.3)

    def test_invalid_inputs(self):
        for rate in (-1, 0, 384001):
            with self.assertRaises(ValueError):
                core.create(rate)
        state, _ = core.create(RATE)
        with self.assertRaises(ValueError):
            core.process(state, bytes(7), 12, True)
        with self.assertRaises(ValueError):
            core.process(state, bytes(8), np.nan, True)
        self.assertEqual(core.process(state, b"", 0, False)[0], b"")

    def test_pcm_scaling_and_channel_order(self):
        x = np.array([[-1, 1], [0.25, -0.25], [0.7, -0.9]], dtype="f")
        for bits in (16, 24, 32):
            raw = core.encode(x, bits)
            width = 2 if bits==16 else 4
            if bits==24:
                self.assertEqual(raw[::4], bytes(x.size))
            decoded = core.decode(raw, 2, width*8, width*2)
            np.testing.assert_allclose(np.frombuffer(decoded, "f").reshape(-1, 2), x,
                                       atol=2**(2-bits))
        packed = bytes.fromhex("000080 ffff7f 000000")
        mono = np.frombuffer(core.decode(packed, 1, 24, 3), "f")
        np.testing.assert_allclose(mono, [-1,-1,1,1,0,0], atol=2e-7)
        surround = np.column_stack((x, x, x))
        np.testing.assert_array_equal(np.frombuffer(core.decode(surround, 6, 0, 24), "f"), x.ravel())
        with self.assertRaises(ValueError):
            core.decode(bytes(8), 2, 32, 4)

    def test_fast_and_portable_paths_agree(self):
        x = loud_master(1)
        outputs = []
        for module in (portable, core):
            p, _ = module.create(RATE, 0)
            outputs.append(np.frombuffer(module.process(p, x, 12, True)[0], "f"))
        np.testing.assert_allclose(*outputs, atol=1e-5)

    def test_capture_and_output_formats_without_devices(self):
        cap = object.__new__(LoopbackCapture)
        cap.is_float, cap.bits, cap.channels, cap.block_align = True, 32, 2, 8
        data = tone(1000, 0.6, 0.02).tobytes()
        self.assertIs(cap._decode(data, 960), data)
        self.assertIs(SharedRender._encode(None, data), data)
        output = object.__new__(ExclusiveRender)
        output.valid_bits = 24
        cap.is_float = False
        raw = output._encode(data)
        np.testing.assert_allclose(np.frombuffer(cap._decode(raw, 960), "f"),
                                   np.frombuffer(data, "f"), atol=2e-7)

    def test_interrupting_crossfade_does_not_click(self):
        p, _ = core.create(RATE, 0)
        x = tone(440, 0.03, 1)
        buf = b"".join(core.process(p, x[i:i+480], 0, (i//4320)%2)[0] for i in range(0,len(x),480))
        y = np.frombuffer(buf, "f")[::2]
        self.assertLess(np.abs(np.diff(y)).max(), 0.008)

    def test_ring_slices_frames_and_preserves_partial_buffers(self):
        ring = _Ring()
        raw = bytes(range(96))
        ring.push(raw[:32])
        ring.push(raw[32:])
        self.assertEqual(ring.take(2), raw[:16])
        self.assertEqual(ring.take(5), raw[16:56])
        ring.trim_to(2)
        self.assertEqual(ring.take(3), raw[-16:])
        self.assertEqual(ring.frames, 0)
