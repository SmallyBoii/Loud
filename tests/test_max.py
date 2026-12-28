"""Max mode on generated signals: louder than Dense, never over the ceiling, and clean where nothing hides an error."""
import unittest

import numpy as np

from build.native import loudcore as portable
from loud.dense import loudcore as core
from reference_dsp import db_to_lin
from test_dense import RATE, loud_master, rms_db, thd, tone

CLEAN, DENSE, MAX = range(3)
CEILING = db_to_lin(-0.3) + 1e-6


def run(x, mode, db=6.0, rate=RATE, block=480, module=core):
    state, _ = module.create(rate, 0.001)
    data = b"".join(module.process(state, x[i:i + block], db, mode)[0] for i in range(0, len(x), block))
    return np.frombuffer(data, np.float32).reshape(-1, 2)


def between_samples(y):
    """Highest peak at eight times the rate."""
    spectrum = np.fft.rfft(y, axis=0)
    return float(np.abs(np.fft.irfft(spectrum, 8 * len(y), axis=0) * 8)[8000:-8000].max())


class MaxMode(unittest.TestCase):
    def test_louder_than_dense_at_every_gain(self):
        for level in (0.0, -9.0):
            x = loud_master() * np.float32(db_to_lin(level))
            for db in (0, 6, 12):
                with self.subTest(level=level, db=db):
                    more = rms_db(run(x, MAX, db)[RATE:]) - rms_db(run(x, DENSE, db)[RATE:])
                    self.assertGreater(more, 1.0 if db else 0.2)

    def test_more_gain_is_louder(self):
        levels = [rms_db(run(loud_master(), MAX, db)[RATE:]) for db in (-12, -6, 0, 6, 12)]
        self.assertEqual(levels, sorted(levels))

    def test_ceiling_holds_at_every_rate(self):
        noise = np.random.default_rng(1).normal(0, 0.5, (24000, 2)).astype(np.float32)
        for rate in (8000, 44100, 48000, 96000, 192000, 384000):
            with self.subTest(rate=rate):
                self.assertLessEqual(np.abs(run(noise, MAX, 24, rate)).max(), CEILING)

    def test_peaks_between_samples_stay_low(self):
        y = run(loud_master(), MAX, 12)[RATE:]
        self.assertLess(between_samples(y), db_to_lin(0.6))
        blunt = np.clip(loud_master() * db_to_lin(6), -CEILING, CEILING)[RATE:]
        self.assertGreater(between_samples(blunt), db_to_lin(1.0))      # what the trimmer has to avoid

    def test_a_pure_tone_hides_nothing_and_stays_clean(self):
        for freq, most in ((50.0, 6), (100.0, 2.5), (1000.0, 0.1)):
            with self.subTest(freq=freq):
                x = tone(freq, 0.9, 3.0)
                blunt = np.clip(x * db_to_lin(6), -CEILING, CEILING)
                self.assertGreater(thd(blunt[-RATE:], freq), 10)
                self.assertLess(thd(run(x, MAX, 12)[-RATE:], freq), most)

    def test_packet_size_does_not_change_the_result(self):
        x = loud_master(1.0)
        expected = run(x, MAX)
        for block in (1, 77, 5000):
            np.testing.assert_array_equal(run(x, MAX, block=block), expected)

    def test_fast_and_portable_builds_agree(self):
        x = loud_master(1.5)
        np.testing.assert_allclose(run(x, MAX), run(x, MAX, module=portable), atol=2e-3)

    def test_after_max_clean_is_only_a_delay_again(self):
        x = loud_master(4.0) * np.float32(0.4)
        state, delay = core.create(RATE, 0.001)
        out = []
        for i in range(0, len(x), 480):
            out.append(core.process(state, x[i:i + 480], 0.0, MAX if i < RATE else CLEAN)[0])
        y = np.frombuffer(b"".join(out), np.float32).reshape(-1, 2)[delay:]
        np.testing.assert_allclose(y[3 * RATE:], x[3 * RATE:3 * RATE + len(y[3 * RATE:])], atol=1e-5)

    def test_only_max_plays_late(self):
        x = np.zeros((RATE, 2), np.float32)
        x[RATE // 2:] = tone(1000.0, 0.3, 0.5)
        _, delay = core.create(RATE)
        starts = [int(np.argmax(np.abs(run(x, mode, 0)[:, 0]) > 1e-3)) - RATE // 2 for mode in (CLEAN, DENSE, MAX)]
        self.assertLess(max(starts[:2]), delay + 20)
        self.assertLess(starts[2], 0.055 * RATE)
        self.assertGreater(starts[2], starts[0] + 1000)

    def test_ceiling_holds_while_switching(self):
        x = np.tile(loud_master(1.0), (6, 1))
        state, _ = core.create(RATE, 0.001)
        out = [core.process(state, x[i:i + 441], 24.0, i // 9000 % 3)[0] for i in range(0, len(x), 441)]
        self.assertLessEqual(np.abs(np.frombuffer(b"".join(out), np.float32)).max(), CEILING)

    def test_sudden_hit_right_at_a_switch_stays_under_the_ceiling(self):
        hit = tone(1000.0, 2.0, 0.2)
        for before, after in ((CLEAN, MAX), (MAX, CLEAN), (DENSE, MAX), (MAX, DENSE)):
            for wait in range(0, 9600, 480):
                with self.subTest(before=before, after=after, wait=wait):
                    state, _ = core.create(RATE, 0.001)
                    core.process(state, np.zeros((RATE // 2, 2), np.float32), 0.0, before)
                    core.process(state, np.zeros((wait, 2), np.float32), 0.0, after)
                    y = np.frombuffer(core.process(state, hit, 0.0, after)[0], np.float32)
                    self.assertLessEqual(np.abs(y).max(), CEILING)

    def test_steady_tone_stays_under_the_ceiling_while_the_paths_overlap(self):
        # 48 cycles fit in Max's extra delay, so the early and late copies add up peak on peak.
        x = tone(48 * RATE / 2281, 0.96, 2.0)
        for before, after in ((CLEAN, MAX), (MAX, CLEAN)):
            state, _ = core.create(RATE, 0.001)
            y = [core.process(state, x[:RATE], 0.0, before)[0], core.process(state, x[RATE:], 1.0, after)[0]]
            self.assertLessEqual(np.abs(np.frombuffer(b"".join(y), np.float32)).max(), CEILING)

    def test_switching_does_not_click(self):
        x = tone(200.0, 0.5, 3.0)
        state, _ = core.create(RATE, 0.001)
        out = [core.process(state, x[i:i + 480], 0.0, i // 24000 % 3)[0] for i in range(0, len(x), 480)]
        y = np.frombuffer(b"".join(out), np.float32).reshape(-1, 2)
        largest = 2 * np.pi * 200 / RATE * CEILING
        self.assertLess(np.abs(np.diff(y[4800:], axis=0)).max(), 1.15 * largest)

    def test_mute_reaches_the_output_at_once(self):
        x = loud_master(1.0)
        state, _ = core.create(RATE, 0.001)
        core.process(state, x, 6.0, MAX)
        y = np.frombuffer(core.process(state, x[:4800], 6.0, MAX, True)[0], np.float32).reshape(-1, 2)
        self.assertEqual(np.abs(y[960:]).max(), 0)      # silent within 20 ms

    def test_silence_stays_silent(self):
        x = np.concatenate([loud_master(1.0), np.zeros((RATE, 2), np.float32)])
        self.assertLess(np.abs(run(x, MAX, 24)[-RATE // 2:]).max(), 1e-6)

    def test_unknown_mode_is_refused(self):
        state, _ = core.create(RATE)
        for mode in (-1, 3):
            with self.assertRaises(ValueError):
                core.process(state, bytes(80), 0.0, mode)


if __name__ == "__main__":
    unittest.main()
