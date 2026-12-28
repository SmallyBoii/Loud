"""Everything Reelgain's window does, without the window: start and stop, keeping Spotify routed, reconnecting,
following the Windows default output, settings, and the state the window shows.

The window (webapp.py) calls these methods from its own threads, so every public method takes the lock.
All Windows access comes in through `Deps`, so tests drive this with fakes.
"""
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from . import devices as device_pick
from .dsp import MAX_GAIN_DB, MIN_GAIN_DB

RETRY_S = 2.0            # between attempts to (re)open the devices while Reelgain should be running
QUIET_S = 2.5            # input silent this long while running: "play something in Spotify"
CHECK_S = 1.0            # routing, default output and Spotify checks
FINISHES = ("black-cherry", "apricot-clay", "porcelain", "orchid", "guava",
            "aubergine", "sea-glass", "patina", "olive-press", "system")
MOTION_CHOICES = ("system", "on", "off")


@dataclass
class Deps:
    list_devices: Callable[[], list]                 # [(endpoint_id, name)]
    default_output: Callable[[], Optional[str]]
    make_engine: Callable[..., Any]                  # (source, output, exclusive, dense) -> Engine-like
    spotify_state: Callable[[list], Any]             # endpoint ids -> SpotifyState
    load_settings: Callable[[], dict]
    save_settings: Callable[[dict], Optional[bool]]
    keeper: Any = None                               # RouteKeeper, or None if Windows lacks per-app routing
    get_volume: Callable[[str], Optional[float]] = lambda _id: None
    set_volume: Callable[[str, float], None] = lambda _id, _level: None
    startup: Any = None                              # module-like: available(), is_enabled(), set_enabled(b)
    clock: Callable[[], float] = time.monotonic
    log: Callable[[str], None] = lambda _msg: None


def short_name(name):
    """'2 - Desk Monitor (AMD High Definition Audio Device)' -> '2 - Desk Monitor'."""
    return name.split(" (", 1)[0] if name else name


class Controller:
    def __init__(self, deps: Deps):
        self.d = deps
        self._lock = threading.RLock()
        s = self._guard(deps.load_settings)
        if not isinstance(s, dict):
            s = {}
        self.saved_source = s.get("source") if isinstance(s.get("source"), str) else None
        name = s.get("source_name")
        self.saved_source_name = name if self.saved_source and isinstance(name, str) else None
        self.exclusive = s.get("exclusive") is True
        self.loudest = s.get("max") is True
        self.dense = s.get("dense") is True and not self.loudest
        self.finish = s.get("finish") if s.get("finish") in FINISHES else FINISHES[0]
        self.motion = s.get("motion") if s.get("motion") in MOTION_CHOICES else "system"
        value = s.get("gain_db", 0.0)
        valid = type(value) in (float, int) and MIN_GAIN_DB <= value <= MAX_GAIN_DB
        self.gain_db = float(value) if valid else 0.0
        self.want_running = valid and s.get("autostart") is True
        rect = s.get("window")
        self.window = rect if (isinstance(rect, list) and len(rect) == 4 and
                               all(type(v) is int and abs(v) < 100000 for v in rect)) else None
        self._volume = self._volume_output = None
        self._volume_due = self._startup_due = -1.0
        self._startup_available = self._startup_on = False
        self._pending_restore = self._routing_error = False
        self._last_save = None
        self.engine = None
        self._retiring = None
        self.closed = False                           # after close(): nothing may start or route again
        self.devices: list[tuple[str, str]] = []
        self.output = self.source = None
        self.problem = None                           # why Reelgain is not running although it should
        self._retry_at = 0.0
        self._next_check = 0.0
        self._quiet_since = None
        self._spotify = None
        if deps.keeper:
            self._restore(deps.keeper.restore_pending)
        self._pick_devices()
        if self.want_running:
            self._launch()

    # ---- helpers ----------------------------------------------------------------------------------

    def _guard(self, fn, *args):
        try:
            return fn(*args)
        except Exception as e:     # a Windows call failing must never take the window down
            self.d.log(f"{getattr(fn, '__name__', 'call')} failed: {e}")
            return None

    def _restore(self, operation):
        self._pending_restore = not self._guard(operation)
        self._routing_error = False
        return not self._pending_restore

    def _save(self):
        data = {"source": self.saved_source, "source_name": self.saved_source_name, "exclusive": self.exclusive, "dense": self.dense,
                "max": self.loudest, "gain_db": self.gain_db, "autostart": self.want_running, "window": self.window,
                "finish": self.finish, "motion": self.motion}
        if self._last_save != data:
            try:
                if self.d.save_settings(data) is not False:
                    self._last_save = data
            except OSError as exc:
                self.d.log(f"settings could not be saved: {exc}")

    def _pick_devices(self):
        self.devices = self._guard(self.d.list_devices) or []
        default = self._guard(self.d.default_output)
        self.output, self.source = device_pick.choose(self.devices, default, None, self.saved_source,
                                                      self.saved_source_name)
        if self.source and self.source != self.saved_source:
            self.saved_source = self.source        # the chosen device came back under a new Windows id
            self._save()

    def _name(self, ident):
        return dict(self.devices).get(ident, "")

    # ---- start / stop -----------------------------------------------------------------------------

    def _launch(self):
        if self.engine or self.closed:
            return
        if self._retiring and self._retiring.running:
            self.problem = "waiting for the previous audio devices to close"
            return
        self._retiring = None
        self._retry_at = self.d.clock() + RETRY_S
        self._pick_devices()
        if not self.output:
            self.problem = "No playback devices found."
            return
        if not self.source:
            self.problem = "no_source"
            return
        engine = None
        try:
            engine = self.d.make_engine(self.source, self.output, self.exclusive, self.dense)
            engine.gain_db = self.gain_db
            engine.loudest = self.loudest
            engine.start()
        except Exception as e:
            self.problem = str(e)
            if engine and engine.running:
                self._retiring = engine
            self.d.log(f"start failed: {e}")
            return
        self.engine, self.problem, self._quiet_since = engine, None, None
        if self.d.keeper:
            self._pending_restore = False
            self._routing_error = self._guard(self.d.keeper.engage, self.source) is None
        self.d.log(f"running: {engine.info}")

    def _halt(self):
        if self.engine:
            self._guard(self.engine.stop)
            if self.engine.running:
                self._retiring = self.engine
            self.engine = None

    def _reopen(self):
        self._halt()
        self._launch()
        if self.engine is None and self.d.keeper:
            self._restore(self.d.keeper.release)

    def start(self):
        with self._lock:
            if self.closed:
                return
            self.want_running = True
            self._save()
            self._launch()

    def stop(self):
        """Stop boosting and put Spotify back. Returns False if Spotify is closed (restore pending)."""
        with self._lock:
            if self.closed:
                return not self._pending_restore
            self.want_running = False
            self.problem = None
            self._halt()
            self._save()
            return self._restore(self.d.keeper.release) if self.d.keeper else True

    def close(self):
        with self._lock:
            if not self.closed:
                self.closed = True
                self._halt()
                if self.d.keeper:
                    self._restore(self.d.keeper.release)
                self._save()   # Keep the user's last Start/Stop choice.
            return self._pending_restore

    # ---- controls ---------------------------------------------------------------------------------

    def set_gain(self, db):
        with self._lock:
            if self.closed or not math.isfinite(db):
                return self.gain_db
            self.gain_db = round(min(max(db, MIN_GAIN_DB), MAX_GAIN_DB) * 2) / 2
            if self.engine:
                self.engine.gain_db = self.gain_db
            self._save()
            return self.gain_db

    def nudge(self, step):
        with self._lock:
            return self.set_gain(0.0 if step == 0 else self.gain_db + step)

    def set_finish(self, finish: str) -> None:
        with self._lock:
            if not self.closed and finish in FINISHES and self.finish != finish:
                self.finish = finish
                self._save()

    def set_motion(self, choice: str) -> None:
        with self._lock:
            if not self.closed and choice in MOTION_CHOICES:
                self.motion = choice
                self._save()

    def set_dense(self, on):
        self._set_mode(bool(on), False)

    def set_max(self, on):
        self._set_mode(False, bool(on))

    def _set_mode(self, dense, loudest):
        """Clean, Dense or Max: one at a time."""
        with self._lock:
            if self.closed or (self.dense, self.loudest) == (dense, loudest):
                return
            self.dense, self.loudest = dense, loudest
            if self.engine:
                self.engine.dense, self.engine.loudest = dense, loudest
            self._save()

    def set_exclusive(self, on):
        """Takes effect by reopening the devices if Reelgain is running."""
        with self._lock:
            if self.closed or self.exclusive == bool(on):
                return
            self.exclusive = bool(on)
            self._save()
            if self.engine:
                self._reopen()

    def set_source(self, ident):
        with self._lock:
            if self.closed or self.engine or ident == self.output or ident not in dict(self.devices):
                return
            self.saved_source = ident
            self.saved_source_name = dict(self.devices)[ident]
            self._pick_devices()
            self._save()

    def set_startup(self, on):
        with self._lock:
            if not self.closed and self.d.startup and self._guard(self.d.startup.available):
                self._startup_due = -1.0
                self._guard(self.d.startup.set_enabled, bool(on))

    def max_volume(self):
        with self._lock:
            if self.output and not self.closed:
                self._volume_due = -1.0
                self._guard(self.d.set_volume, self.output, 1.0)

    def remember_window(self, x, y, width, height):
        with self._lock:
            self.window = [int(x), int(y), int(width), int(height)]
            self._save()

    # ---- the periodic job -------------------------------------------------------------------------

    def tick(self):
        """Call ~10 times a second."""
        with self._lock:
            if self.closed:
                return
            now = self.d.clock()
            if self.engine and not self.engine.running:
                self.problem = self.engine.error or "the audio device went away"
                self.d.log(f"engine ended ({self.problem}); reconnecting")
                self._halt()
                if self.d.keeper:
                    self._restore(self.d.keeper.release)
                self._retry_at = now + RETRY_S
            if self.want_running and not self.engine and now >= self._retry_at:
                self._launch()
            if now >= self._next_check:
                self._next_check = now + CHECK_S
                self._periodic()

    def _periodic(self):
        if not self.engine:
            self._pick_devices()
        else:
            default = self._guard(self.d.default_output)
            if default and default != self.engine.output_id:
                devices = self._guard(self.d.list_devices)
                if devices and default in dict(devices):
                    chosen, _ = device_pick.choose(devices, default, None, self.saved_source,
                                                   self.saved_source_name)
                    if chosen != self.engine.output_id:
                        self.d.log("playback output changed")
                        self._reopen()
        self._spotify = None
        if self.engine:
            ids = [self.source] + [i for i, _ in self.devices if i != self.source]
            self._spotify = self._guard(self.d.spotify_state, ids)
            if self.d.keeper:
                pids = self._spotify.pids if self._spotify else None
                self._routing_error = self._guard(self.d.keeper.tick, pids) is None
        elif self._pending_restore:
            self._restore(self.d.keeper.restore_pending)

    def _refresh_controls(self, now):
        if self.output != self._volume_output or now >= self._volume_due:
            self._volume_output = self.output
            self._volume = self._guard(self.d.get_volume, self.output) if self.output else None
            self._volume_due = now + 0.4
        if now >= self._startup_due:
            startup = self.d.startup
            self._startup_available = bool(startup and self._guard(startup.available))
            self._startup_on = bool(self._startup_available and self._guard(startup.is_enabled))
            self._startup_due = now + 2.0

    # ---- what the window shows --------------------------------------------------------------------

    def snapshot(self, history: bool = True):
        with self._lock:
            now = self.d.clock()
            in_peak = out_peak = reduction = 0.0
            wave: list[tuple[float, bool]] = []
            if self.engine:
                in_peak, out_peak, reduction = self.engine.meters.take()
                if history:
                    wave = self.engine.meters.wave()
                if in_peak > 1e-4:
                    self._quiet_since = None
                elif self._quiet_since is None:
                    self._quiet_since = now
            phase, headline, pill, level = self._headline(now)
            self._refresh_controls(now)
            return {
                "phase": phase, "headline": headline, "pill": pill, "pill_level": level,
                "running": self.engine is not None, "want_running": self.want_running,
                "finish": self.finish, "motion": self.motion,
                "in_peak": in_peak, "out_peak": out_peak, "reduction": reduction,
                "gain_db": self.gain_db, "dense": self.dense, "max": self.loudest, "exclusive": self.exclusive,
                "startup_available": self._startup_available,
                "startup_on": self._startup_on,
                "plays_on": self._name(self.output) or "No output found",
                "source": self.source,
                "source_name": self._name(self.source) or self.saved_source_name,
                "source_state": self._source_state(),
                "sources": [{"id": i, "name": n} for i, n in self.devices if i != self.output],
                "source_locked": self.engine is not None,
                "afterwards": self._afterwards(),
                "volume": self._volume,
                "wave": wave,
            }

    def _source_state(self):
        """ok, choose (nothing chosen yet), missing (chosen but not connected), is_output (chosen device is
        now the Windows default) or none (no second device to choose from)."""
        if self.source:
            return "ok"
        if self.saved_source:
            return "is_output" if self.saved_source == self.output else "missing"
        return "choose" if any(i != self.output for i, _ in self.devices) else "none"

    def _headline(self, now):
        """(phase, headline, pill, pill_level). Pill levels: ok, info, warn, bad."""
        sp = self._spotify
        if not self.engine and self.output:
            state = self._source_state()
            name = short_name(self.saved_source_name or "") or "The silent input you chose"
            if state == "none":
                return "needs_device", "Reelgain needs a second output", "Spotify needs somewhere silent to go", "bad"
            if state == "choose":
                return ("needs_choice", "Choose a silent input",
                        "Pick the output Spotify detours through", "warn")
            if state == "missing":
                return ("needs_choice", "Silent input not connected",
                        f"{name} isn't connected. Reconnect it or choose another.", "warn")
            if state == "is_output":
                return ("needs_choice", "Choose another silent input",
                        f"{name} is now your Windows default output", "warn")
        if self.engine:
            if sp is not None and not sp.running:
                return "waiting", "Waiting for Spotify", "Open Spotify and play a song", "info"
            if self._routing_error:
                return "ready", "Checking Spotify", "Could not switch its output. Retrying automatically.", "warn"
            if sp and sp.playing_on and sp.playing_on != self.source:
                source = short_name(self._name(self.source))
                return "ready", "Audio bypasses Reelgain", f"Set Spotify to {source} in Volume mixer", "warn"
            if self._quiet_since is not None and now - self._quiet_since >= QUIET_S:
                return "ready", "Ready", "Play something in Spotify", "info"
            return "boosting", "Boosting Spotify", f"Spotify sent to {short_name(self._name(self.source))}", "ok"
        if self.want_running:
            reason = self.problem or "opening the audio devices"
            return "reconnecting", "Reconnecting", reason, "warn"
        if self.problem:
            return "off", "Reelgain is off", self.problem, "bad"
        if self._pending_restore:
            return "off", "Reelgain is off", "Spotify goes back to normal as soon as it opens", "info"
        return "off", "Reelgain is off", "Spotify plays normally", "info"

    def _afterwards(self):
        if not self.d.keeper:
            return "Set Spotify's output back to Default in Volume mixer"
        return f"Spotify goes back to {short_name(self._name(self.output)) or 'your speakers'}"
