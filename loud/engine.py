"""Real-time loop: loopback capture -> gain -> limiter -> headphone output."""
import ctypes
import logging
import math
import threading
import time
from collections import deque
from contextlib import ExitStack
from ctypes import byref, wintypes

from . import wasapi
from .config import LOG_PATH
from .dense import FRAME_BYTES, loudcore
from .dsp import lin_to_db

log = logging.getLogger("loud")

POLL_S = 0.002
TARGET_QUEUE_S = 0.025      # audio kept queued in the output device: the main latency knob
LOW_WATER_S = 0.006         # below this with nothing to play, the output gets silence instead of starving
PRIME_S = 0.012             # audio to accumulate before (re)starting playback after a gap
RING_HIGH_S = 0.080         # capture backlog beyond this means the two clocks drifted; trim it
RING_TRIM_TO_S = 0.030
FADE_OUT_S = 0.05


WAVE_COLUMNS = 220          # the window's waveform shows the last WAVE_SECONDS in this many columns
WAVE_SECONDS = 6.0
WAVE_FLOOR_DB = -36.0       # a column's loudness is shown from this level (empty) up to 0 dBFS (full height)
HELD_DB = 0.5               # a column counts as held when the limiter turned it down by at least this much


class Meters:
    """Peaks accumulated since the last `take()`, so the UI sees silence as silence, plus a short history for
    the waveform: one (level, held) pair per column. `level` is the column's average loudness (RMS) on a dB
    scale from WAVE_FLOOR_DB (0.0) to 0 dBFS (1.0); peaks are useless here because loud masters touch the top
    in every column. `held` means the limiter turned that moment down by at least HELD_DB."""

    def __init__(self, rate=48000):
        self.in_peak = 0.0
        self.out_peak = 0.0
        self.reduction_db = 0.0
        self.history = deque(maxlen=WAVE_COLUMNS)
        self.set_rate(rate)

    def set_rate(self, rate):
        self._column_frames = max(1, int(rate * WAVE_SECONDS / WAVE_COLUMNS))
        self._frames = 0
        self._col_energy = 0.0
        self._col_reduction = 0.0

    def feed(self, sum_squares, frames, reduction_db):
        """Called by the engine for every block it plays: the block's summed squared samples (both channels),
        its length, and the most gain reduction the limiter applied in it."""
        # Fractionally allocate boundary packets, keeping six seconds on screen
        # regardless of how Windows splits capture packets.
        if frames <= 0:
            return
        power = sum_squares / frames
        while frames:
            take = min(frames, self._column_frames - self._frames)
            self._col_energy += power * take
            self._col_reduction = max(self._col_reduction, reduction_db)
            self._frames += take
            frames -= take
            if self._frames == self._column_frames:
                rms = math.sqrt(self._col_energy / (2 * self._frames))
                level = (lin_to_db(rms) - WAVE_FLOOR_DB) / -WAVE_FLOOR_DB
                self.history.append((round(min(max(level, 0.0), 1.0), 3), self._col_reduction >= HELD_DB))
                self._frames, self._col_energy, self._col_reduction = 0, 0.0, 0.0

    def wave(self):
        return list(self.history)

    def take(self):
        values = (self.in_peak, self.out_peak, self.reduction_db)
        self.in_peak = self.out_peak = self.reduction_db = 0.0
        return values


class _Ring:
    def __init__(self):
        self._chunks = deque()
        self.frames = 0

    def push(self, block):
        data = memoryview(block).cast("B")
        self._chunks.append(data)
        self.frames += len(data) // FRAME_BYTES

    def take(self, n):
        out = []
        left = min(self.frames, n) * FRAME_BYTES
        self.frames -= left // FRAME_BYTES
        while left:
            head = self._chunks.popleft()
            if len(head) > left:
                self._chunks.appendleft(head[left:])
                head = head[:left]
            out.append(head)
            left -= len(head)
        return out[0] if len(out) == 1 else b"".join(out)

    def trim_to(self, n, blend_frames=0):
        skip = self.frames - n
        if skip <= 0:
            return
        blend = min(n, skip, blend_frames)
        if blend < 2:
            self.take(skip)
            return
        # Only on a backlog. Ease across the splice instead of jumping to an
        # unrelated sample, which can create a click at full gain.
        old = memoryview(self.take(blend)).cast("f")
        self.take(skip - blend)
        data = bytearray(self.take(blend))
        new = memoryview(data).cast("f")
        for i in range(blend):
            x = i / (blend - 1)
            weight = x*x*(3 - 2*x)
            for j in (2*i, 2*i+1):
                new[j] = old[j] + weight*(new[j]-old[j])
        self._chunks.appendleft(memoryview(data))
        self.frames += blend


def _boost_thread_priority(cleanup, libraries=ctypes.windll):
    try:
        if libraries.winmm.timeBeginPeriod(1) == 0:
            cleanup.callback(libraries.winmm.timeEndPeriod, 1)
        avrt = libraries.avrt
        avrt.AvSetMmThreadCharacteristicsW.restype = ctypes.c_void_p
        handle = avrt.AvSetMmThreadCharacteristicsW("Pro Audio", byref(wintypes.DWORD(0)))
        if handle:
            cleanup.callback(avrt.AvRevertMmThreadCharacteristics, ctypes.c_void_p(handle))
    except (OSError, AttributeError):
        log.warning("audio thread priority unavailable")


def _open_wasapi(source_id, output_id, exclusive):
    capture = wasapi.LoopbackCapture(source_id)
    try:
        render_class = wasapi.ExclusiveRender if exclusive else wasapi.SharedRender
        return capture, render_class(output_id, capture.rate)
    except Exception:
        capture.close()
        raise


class Engine:
    """`exclusive=False` plays into the normal Windows mixer (other apps keep working);
    `exclusive=True` takes the output over and bypasses Windows effects."""

    def __init__(self, source_id, output_id, exclusive=False, open_devices=None, dense=False,
                 clock=time.monotonic, sleep=time.sleep):
        self._clock, self._sleep = clock, sleep
        self.source_id = source_id
        self.output_id = output_id
        self.exclusive = exclusive
        self._hardware = open_devices is None
        self._open_devices = open_devices or (lambda src, out: _open_wasapi(src, out, exclusive))
        self.gain_db = 0.0
        self.dense = dense             # multiband compression + presence before the limiter (see dense.py)
        self.loudest = False           # Max: Dense, then peaks trimmed where the music hides it (native/trim.h)
        self.meters = Meters()
        self.error = None
        self.info = ""
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="loud-engine", daemon=True)

    @property
    def running(self):
        return self._thread.is_alive()

    def start(self, timeout=5.0):
        """Open the devices and start streaming. Raises wasapi.WasapiError if that fails."""
        self._thread.start()
        if not self._ready.wait(timeout):
            self._stop.set()
            raise wasapi.WasapiError("timed out opening the audio devices")
        if self.error:
            raise wasapi.WasapiError(self.error)

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _run(self):
        try:
            with ExitStack() as cleanup:
                if self._hardware:
                    wasapi.init_com()
                    cleanup.callback(wasapi.release_com)
                    _boost_thread_priority(cleanup)
                capture, render = self._open_devices(self.source_id, self.output_id)
                cleanup.callback(capture.close)
                cleanup.callback(render.close)
                if self._stop.is_set():
                    return
                rate = capture.rate
                target = min(int(rate * TARGET_QUEUE_S), int(render.buffer_frames * 0.6))
                low_water = int(rate * LOW_WATER_S)
                prime = int(rate * PRIME_S)
                processor, delay = loudcore.create(rate)
                self.meters.set_rate(rate)
                render.prefill(target)
                self.info = (f"{render.describe()}, "
                             f"~{(target + delay) * 1000 // rate} ms added latency{', about 50 more in Max' if self.loudest else ''}")
                self._ready.set()
                self._stream(capture, render, _Ring(), processor, rate, target, low_water, prime)
        except (wasapi.WasapiError, OSError) as e:
            self.error = str(e) if isinstance(e, wasapi.WasapiError) else wasapi.explain(e)
            log.warning("engine stopped: %s", self.error)
        except Exception as e:  # anything unexpected: report it rather than dying silently
            log.exception("engine crashed")
            self.error = f"unexpected error ({type(e).__name__}: {e}); details are in {LOG_PATH}"
        finally:
            self._ready.set()

    def _stream(self, capture, render, ring, processor, rate, target, low_water, prime):
        playing = False
        fade_out_until = None
        minimum = max(1, min(target, render.period_frames // 4))
        # With enough audio queued, wake twice per device period. Keep the
        # short poll for small buffers, stalls, and the final fade.
        interval = min(0.006, render.period_frames / (2 * rate))
        high, trim = int(rate * RING_HIGH_S), int(rate * RING_TRIM_TO_S)
        while True:
            if self._stop.is_set() and fade_out_until is None:
                fade_out_until = self._clock() + FADE_OUT_S
            if fade_out_until is not None and self._clock() >= fade_out_until:
                return

            fresh = capture.read()
            if len(fresh):
                ring.push(fresh)
            if ring.frames > high:
                ring.trim_to(trim, rate // 250)
            if not playing and ring.frames >= prime:
                playing = True

            queued = render.queued()
            room = target - queued  # target is already capped at 60% of the device buffer
            pause = POLL_S if fade_out_until is not None else interval
            # An isolated notification shorter than the priming threshold must
            # not remain queued and play much later when the next song begins.
            if room >= minimum and (queued < low_water or (ring.frames and playing)):
                if ring.frames:
                    block = ring.take(min(room, ring.frames))
                else:
                    block = bytes(room * FRAME_BYTES)
                    playing = False
                pcm, incoming, peak, lowest, energy = loudcore.process(
                    processor, block, self.gain_db, 2 if self.loudest else int(self.dense),
                    fade_out_until is not None)
                render.write(pcm)
                frames = len(pcm) // FRAME_BYTES
                queued += frames
                reduction = -lin_to_db(lowest)
                self.meters.in_peak = max(self.meters.in_peak, incoming)
                self.meters.out_peak = max(self.meters.out_peak, peak)
                self.meters.feed(energy, frames, reduction)
                self.meters.reduction_db = max(self.meters.reduction_db, reduction)
            self._sleep(max(POLL_S, min(pause, (queued - low_water) / rate)))
