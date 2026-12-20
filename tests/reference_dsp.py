"""Gain and look-ahead limiter. Block-size independent: state carries across calls."""
import math

import numpy as np

MAX_GAIN_DB = 24.0
MIN_GAIN_DB = -24.0


def db_to_lin(db):
    return 10.0 ** (db / 20.0)


def lin_to_db(x):
    return 20.0 * math.log10(max(x, 1e-9))


def sliding_min(x, w):
    """min(x[i:i + w]) for every full window, in O(n) (van Herk / Gil-Werman): split into blocks of w,
    take running minima forwards and backwards inside each block, and combine the two at each window."""
    n = len(x)
    if n < w:
        return np.empty(0, dtype=x.dtype)
    m = n - w + 1
    padded = np.concatenate([x, np.full((-n) % w, np.inf, dtype=x.dtype)]).reshape(-1, w)
    forward = np.minimum.accumulate(padded, axis=1).ravel()
    backward = np.minimum.accumulate(padded[:, ::-1], axis=1)[:, ::-1].ravel()
    return np.minimum(backward[:m], forward[w - 1:w - 1 + m])


class Limiter:
    """Brick-wall peak limiter for stereo float audio.

    It delays the audio by `lookahead_ms` and starts turning the gain down that long before a peak
    arrives, so the output never exceeds `ceiling_db` and the gain change is smooth rather than a
    hard clip. Afterwards the gain recovers over roughly `release_ms`.
    """

    def __init__(self, rate, ceiling_db=-0.3, lookahead_ms=3.0, release_ms=120.0):
        self.look = max(1, int(rate * lookahead_ms / 1000.0))
        self.ceiling = db_to_lin(ceiling_db)
        self.release = math.exp(-1.0 / (rate * release_ms / 1000.0))
        self._hold = max(1, int(rate * 0.0035))
        self._audio = np.zeros((self.look, 2), dtype=np.float32)   # samples waiting to be output
        self._required = np.ones(self.look + self._hold, dtype=np.float32)      # gain each of those samples needs
        self._floor_hist = np.ones(self.look - 1, dtype=np.float32)
        self._att = 0.0        # current attenuation, as -ln(gain); 0 = no gain reduction

    @property
    def latency_frames(self):
        return self.look

    _CHUNK = 2048   # bound the exponent even during 10x recovery

    def _gains(self, target, steps):
        """Per-sample gain: attack instantly to `target`, release exponentially (in dB) towards it.

        The recursion att[i] = max(A[i], r * att[i-1]) with A = -ln(target) is a running maximum of
        A[j] * r ** (i - j), so it is computed with one numpy accumulate per chunk instead of a Python loop."""
        r = self.release
        out = np.empty(len(target), dtype=np.float32)
        for start in range(0, len(target), self._CHUNK):
            a = -np.log(np.clip(target[start:start + self._CHUNK], 1e-9, 1.0))
            powers = r ** np.cumsum(steps[start:start + len(a)], dtype=np.float64)
            held = np.maximum.accumulate(a / powers)
            att = powers * np.maximum(held, self._att)
            self._att = float(att[-1])
            out[start:start + len(a)] = np.exp(-att)
        return out

    def process(self, block, dense=False):
        """Limit an (N, 2) float32 block. Returns (output, lowest_gain_used); output is delayed by `latency_frames`."""
        n = len(block)
        if n == 0:
            return block, 1.0
        peak = np.maximum(np.abs(block[:, 0]), np.abs(block[:, 1]))
        required = np.minimum(1.0, self.ceiling / np.maximum(peak, 1e-9)).astype(np.float32)
        ext_required = np.concatenate([self._required, required])
        ext_audio = np.concatenate([self._audio, block])

        # Dense holds recent peaks to reduce gain modulation on sustained bass.
        past = self._hold if dense else 0
        floor = sliding_min(ext_required[self._hold - past:], self.look + past + 1)
        # Average it over the last `look` samples so the fall is a smooth ramp that lands on the peak.
        ext_floor = np.concatenate([self._floor_hist, floor])
        csum = np.concatenate([[0.0], np.cumsum(ext_floor, dtype=np.float64)])
        target = (csum[self.look:] - csum[:-self.look]) / self.look

        # Advance the release clock faster only on sharp changes in required gain.
        steps = np.ones(n)
        if dense:
            req = ext_required[self._hold - 1:self._hold + n]
            steps[np.abs(np.diff(req)) > 0.04 * req[1:]] = 10
        g = self._gains(target, steps)

        self._audio = ext_audio[n:]
        self._required = ext_required[n:]
        self._floor_hist = ext_floor[n:]
        out = ext_audio[:n] * g[:, None]
        np.clip(out, -self.ceiling, self.ceiling, out=out)
        return out, float(g.min())



class GainStage:
    """Smoothed gain with a slow fade-in after start, so nothing ever jumps to full level."""

    def __init__(self, rate, fade_in_s=1.5):
        self._rate = rate
        self._fade_frames = max(1, int(rate * fade_in_s))
        self._played = 0
        self._current = 0.0

    def process(self, block, target_db, mute=False):
        n = len(block)
        if n == 0:
            return block
        target = 0.0 if mute else db_to_lin(min(max(target_db, MIN_GAIN_DB), MAX_GAIN_DB))
        if self._current == target and self._played >= self._fade_frames:
            return block * np.float32(target)
        ramp = self._current + (target - self._current) * (np.arange(1, n + 1, dtype=np.float32) / n)
        self._current = target
        if self._played < self._fade_frames:
            progress = np.clip((self._played + np.arange(n)) / self._fade_frames, 0.0, 1.0)
            ramp = ramp * (progress * progress).astype(np.float32)
            self._played += n
        return block * ramp[:, None]
