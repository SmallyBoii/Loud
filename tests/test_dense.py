"""Dense mode on generated signals: it must add back up exactly, stay clean, and actually be louder."""
import unittest

import numpy as np

from reference_dense import DenseProcessor, band_kernels, gain_reduction
from reference_dsp import GainStage, Limiter, db_to_lin

RATE = 48000
FLAT = ((100.0, 1.0, 10.0, 100.0, 0.0),) * 3          # thresholds no signal reaches, no make-up


def tone(freq, amp, seconds=1.0):
    t = np.arange(int(RATE * seconds)) / RATE
    mono = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.stack([mono, mono], axis=1)


def loud_master(seconds=4.0, seed=3):
    """Noise shaped like a loud modern master: pink-ish, with kick-drum bursts, peaks near full scale."""
    rng = np.random.default_rng(seed)
    n = int(RATE * seconds)
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white) / np.sqrt(np.maximum(np.fft.rfftfreq(n, 1 / RATE), 20.0))
    music = np.fft.irfft(spec, n)
    t = np.arange(n) / RATE
    kick = np.sin(2 * np.pi * 55 * t) * np.exp(-((t % 0.5) / 0.08))
    x = music / np.abs(music).max() * 0.6 + kick * 0.5
    x = x / np.abs(x).max() * 0.97
    return np.stack([x, x], axis=1).astype(np.float32)


def run(proc, x, on=True, block=480):
    return np.concatenate([proc.process(x[i:i + block], on) for i in range(0, len(x), block)])


def thd(y, freq):
    """Total harmonic distortion of a steady sine, in percent."""
    y = y[:, 0] * np.hanning(len(y))
    spec = np.abs(np.fft.rfft(y))
    bin_hz = RATE / len(y)

    def power(f):
        k = int(round(f / bin_hz))
        return float(np.sum(spec[max(k - 3, 0):k + 4] ** 2))
    fundamental = power(freq)
    harmonics = sum(power(freq * h) for h in range(2, 10) if freq * h < RATE / 2)
    return 100 * np.sqrt(harmonics / fundamental)


def chain(x, gain_db, dense):
    gain, proc, lim = GainStage(RATE, fade_in_s=0.001), DenseProcessor(RATE), Limiter(RATE)
    out = []
    for i in range(0, len(x), 480):
        b = gain.process(x[i:i + 480], gain_db)
        b = proc.process(b, dense)
        out.append(lim.process(b, dense)[0])
    return np.concatenate(out)


def rms_db(y):
    return 20 * np.log10(np.sqrt(np.mean(y.astype(np.float64) ** 2)))


class DenseTests(unittest.TestCase):
    def test_bands_add_back_up_to_the_original(self):
        kernels = band_kernels(RATE, presence=False)
        total = np.sum(kernels, axis=0)
        expected = np.zeros_like(total)
        expected[(len(total) - 1) // 2] = 1.0
        np.testing.assert_allclose(total, expected, atol=1e-12)

    def test_without_compression_or_presence_it_is_a_pure_delay(self):
        proc = DenseProcessor(RATE, bands=FLAT, presence=False)
        x = loud_master(1.0)
        y = run(proc, x)
        d = proc.latency_frames
        np.testing.assert_allclose(y[d:], x[:-d], atol=1e-5)

    def test_off_is_the_delayed_original_with_the_same_latency(self):
        proc = DenseProcessor(RATE)
        x = loud_master(0.5)
        y = run(proc, x, on=False)
        d = proc.latency_frames
        np.testing.assert_array_equal(y[d:], x[:-d])
        self.assertLess(d / RATE, 0.010)

    def test_latency_is_about_the_same_at_any_rate(self):
        for rate in (44100, 48000, 96000, 192000):
            self.assertAlmostEqual(DenseProcessor(rate).latency_frames / rate, 0.008, delta=0.001)

    def test_switching_crossfades_without_a_jump(self):
        proc = DenseProcessor(RATE)
        x = tone(440, 0.3, 1.0)
        first = run(proc, x[:24000], on=False)
        second = run(proc, x[24000:], on=True)
        y = np.concatenate([first, second])[proc.latency_frames + 100:]
        steepest_sine = 2 * np.pi * 440 / RATE * 0.3 * db_to_lin(8.5)     # tone slope at the highest make-up
        self.assertLess(np.abs(np.diff(y[:, 0])).max(), steepest_sine * 1.2)

    def test_a_loud_sine_stays_clean(self):
        y = run(DenseProcessor(RATE), tone(1000, 0.5, 2.0))[RATE:]      # settled second half
        self.assertLess(thd(y, 1000), 0.5)

    def test_bass_sine_stays_clean_too(self):
        y = run(DenseProcessor(RATE), tone(80, 0.5, 3.0))[RATE * 2:]
        self.assertLess(thd(y, 80), 1.0)

    def test_dense_is_louder_than_clean_at_the_same_ceiling(self):
        x = loud_master()
        clean, dense = chain(x, 0.0, False)[RATE:], chain(x, 0.0, True)[RATE:]
        self.assertLessEqual(np.abs(dense).max(), db_to_lin(-0.3) + 1e-6)
        self.assertGreater(rms_db(dense) - rms_db(clean), 3.0)

    def test_quieter_songs_gain_the_most(self):
        x = loud_master(seed=5) * 0.25
        self.assertGreater(rms_db(chain(x, 6.0, True)[RATE:]) - rms_db(chain(x, 6.0, False)[RATE:]), 6.0)

    def test_loud_song_at_high_boost_gains_little_but_never_loses(self):
        # The honest limit: a loud master at +12 dB is already as dense as a clean process can make it.
        x = loud_master()
        diff = rms_db(chain(x, 12.0, True)[RATE:]) - rms_db(chain(x, 12.0, False)[RATE:])
        self.assertGreater(diff, -0.5)
        self.assertLess(diff, 1.5)

    def test_dense_recovery_is_independent_of_packet_size(self):
        for rate in (44100, 48000, 96000, 192000):
            x = np.random.default_rng(rate).normal(size=(12345, 2)).astype(np.float32) * 12
            ref = Limiter(rate).process(x, True)[0]
            lim = Limiter(rate)
            y = np.concatenate([lim.process(b, True)[0] for b in np.split(x, [1, 45, 390, 999, 3000])])
            np.testing.assert_allclose(y, ref, atol=1e-6)
            self.assertLessEqual(np.abs(y).max(), db_to_lin(-0.3) + 1e-6)

    def test_boosted_bass_distortion(self):
        for freq, limit in [(40, 1.5), (80, 0.3)]:
            y = chain(tone(freq, 0.5, 2), 12, True)[RATE:]
            self.assertLess(thd(y, freq), limit)

    def test_dense_makeup_and_peak_recovery(self):
        x = loud_master()
        self.assertGreater(rms_db(chain(x, 12, True)[RATE:]), -9.4)
        quiet = x * 0.05
        self.assertGreater(rms_db(chain(quiet, 0, True)[RATE:]) - rms_db(quiet[RATE:]), 9.5)

    def test_gain_reduction_curve(self):
        self.assertEqual(gain_reduction(-40, -24, 3), 0.0)
        self.assertAlmostEqual(gain_reduction(-12, -24, 3), 8.0)
        knee = gain_reduction(-24, -24, 3)
        self.assertTrue(0.0 < knee < 1.0)


if __name__ == "__main__":
    unittest.main()
