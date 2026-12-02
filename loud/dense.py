"""Dense mode: louder-sounding Spotify with very little distortion.

Clean mode stops getting louder once peaks reach the ceiling. Dense mode raises the average level instead:

  1. Split into three bands (below 200 Hz, 200 Hz to 2.5 kHz, above 2.5 kHz) with linear-phase FIR
     filters that add back up to exactly the original (high = original - the two lower ones).
  2. Compress each band on its own, slowly (milliseconds, not per sample), so a loud kick drum does not
     pull the vocals down and the waveform is never bent into new harmonics the way clipping does.
  3. A gentle presence lift (+2.5 dB around 3 kHz), where hearing is most sensitive, built into the
     same filters.

The limiter after it still guarantees the ceiling. Filtering is done with FFTs (overlap-save), so it is
cheap and the latency is fixed: `latency_frames` (about 8 ms). The processor always runs; switching Dense
mode on or off crossfades between the processed sound and the equally delayed original, so the delay
never changes and switching never clicks.
"""
import math

import numpy as np

CROSSOVERS_HZ = (200.0, 2500.0)
FILTER_S = 0.012                  # band filter length; sets how sharp the crossovers are
PRESENCE_S = 0.004
PRESENCE_HZ, PRESENCE_DB, PRESENCE_OCTAVES = 3000.0, 2.5, 0.6
HOP_S = 64 / 48000                # compressor step (1.3 ms), the same at every sample rate
FADE_S = 0.15                     # crossfade when switching on or off

# Per band: threshold dBFS, ratio, attack ms, release ms, make-up dB. Chosen by measurement (tests/test_dense.py):
# about +4 dB louder than clean mode on a loud master at 0 dB boost and +4 to +8 dB on quieter songs, with
# under 0.2 % distortion. On an already-loud song at +12 dB it adds almost nothing: the limiter has already
# taken it as far as a clean process can.
BANDS = ((-10.0, 4.0, 20.0, 200.0, 8.0),
         (-10.0, 4.0, 8.0, 150.0, 8.0),
         (-12.0, 4.0, 3.0, 100.0, 8.0))
KNEE_DB = 6.0


def _odd(n):
    n = max(3, int(n))
    return n if n % 2 else n + 1


def _lowpass(fc, n, rate):
    m = np.arange(n) - (n - 1) / 2
    h = np.sinc(2 * fc / rate * m) * np.blackman(n)
    return h / h.sum()


def _presence(n, rate):
    """Linear-phase FIR with a smooth bell of PRESENCE_DB at PRESENCE_HZ (0 dB elsewhere)."""
    size = 1 << int(math.ceil(math.log2(n * 8)))
    f = np.fft.rfftfreq(size, 1 / rate)
    octaves = np.log2(np.maximum(f, 1.0) / PRESENCE_HZ)
    gain = 10 ** (PRESENCE_DB * np.exp(-0.5 * (octaves / PRESENCE_OCTAVES) ** 2) / 20)
    h = np.roll(np.fft.irfft(gain, size), (n - 1) // 2)[:n] * np.hanning(n + 2)[1:-1]
    return h / h.sum() * gain[0]


def band_kernels(rate, presence=True):
    """Three FIR kernels of the same odd length; their sum is a pure delay (times the presence lift)."""
    n = _odd(rate * FILTER_S)
    delta = np.zeros(n)
    delta[(n - 1) // 2] = 1.0
    low, lowmid = (_lowpass(fc, n, rate) for fc in CROSSOVERS_HZ)
    kernels = [low, lowmid - low, delta - lowmid]
    if presence:
        p = _presence(_odd(rate * PRESENCE_S), rate)
        kernels = [np.convolve(k, p) for k in kernels]
    return kernels


def gain_reduction(level_db, threshold, ratio, knee=KNEE_DB):
    """Soft-knee downward compression: dB to take off at this level."""
    over = level_db - threshold
    if over <= -knee / 2:
        return 0.0
    slope = 1.0 - 1.0 / ratio
    if over >= knee / 2:
        return slope * over
    return slope * (over + knee / 2) ** 2 / (2 * knee)


class _Band:
    def __init__(self, rate, threshold, ratio, attack_ms, release_ms, makeup_db):
        self.rate, self.threshold, self.ratio, self.makeup = rate, threshold, ratio, makeup_db
        self.attack_s, self.release_s = attack_ms / 1000.0, release_ms / 1000.0
        self.env_db = -90.0
        self.last_gain = 1.0
        self.hop = max(16, int(round(rate * HOP_S)))

    def gains(self, y):
        """Per-sample linear gain for this band's (n, 2) signal."""
        n, hop = len(y), self.hop
        power = np.square(y, dtype=np.float64).mean(axis=1)
        steps = -(-n // hop)
        padded = np.zeros(steps * hop)
        padded[:n] = power
        lengths = np.full(steps, hop)
        lengths[-1] = n - (steps - 1) * hop
        levels = (10.0 * np.log10(padded.reshape(steps, hop).sum(axis=1) / lengths + 1e-12)).tolist()
        attack = np.exp(-lengths / (self.rate * self.attack_s)).tolist()
        release = np.exp(-lengths / (self.rate * self.release_s)).tolist()
        ends = [-1.0] + (np.arange(steps) * hop + lengths - 1.0).tolist()
        values = [self.last_gain]
        env = self.env_db
        for level, up, down in zip(levels, attack, release):
            env = level + (up if level > env else down) * (env - level)
            g_db = self.makeup - gain_reduction(env, self.threshold, self.ratio)
            values.append(10 ** (g_db / 20))
        self.env_db = env
        self.last_gain = values[-1]
        return np.interp(np.arange(n, dtype=np.float64), ends, values)


class DenseProcessor:
    def __init__(self, rate, bands=BANDS, presence=True):
        self.rate = rate
        self._kernels = band_kernels(rate, presence)
        self._n = len(self._kernels[0])
        self.latency_frames = (self._n - 1) // 2
        self._hist = np.zeros((self._n - 1, 2), dtype=np.float32)
        self._spectra = {}
        self._bands = [_Band(rate, *b) for b in bands]
        self._mix = 0.0
        self._fade_step = 1.0 / max(1, int(rate * FADE_S))

    def _spectrum(self, size):
        if size not in self._spectra:
            self._spectra[size] = [np.fft.rfft(k, size)[:, None] for k in self._kernels]
        return self._spectra[size]

    def process(self, block, on):
        """(N, 2) float32 in, the same length out, delayed by `latency_frames`."""
        n = len(block)
        if n == 0:
            return block
        ext = np.concatenate([self._hist, block])
        self._hist = ext[-(self._n - 1):]
        start = self._n - 1
        dry = ext[start - self.latency_frames:start - self.latency_frames + n]

        target = 1.0 if on else 0.0
        if self._mix == target == 0.0:
            for band in self._bands:          # keep the compressors' memory warm but skip the filtering
                band.last_gain = 10 ** (band.makeup / 20)
            return dry
        size = 1 << int(math.ceil(math.log2(len(ext))))
        spectrum = np.fft.rfft(ext, size, axis=0)
        wet = np.zeros((n, 2), dtype=np.float64)
        for band, h in zip(self._bands, self._spectrum(size)):
            y = np.fft.irfft(spectrum * h, size, axis=0)[start:start + n]
            wet += y * band.gains(y)[:, None]

        step = self._fade_step if target > self._mix else -self._fade_step
        mix = np.clip(self._mix + step * np.arange(1, n + 1), 0.0, 1.0)
        self._mix = float(mix[-1])
        out = dry + (wet - dry) * mix[:, None]
        return out.astype(np.float32)
