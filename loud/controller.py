"""Everything Loud's window does, without the window: start and stop, keeping Spotify routed, reconnecting,
following the Windows default output, settings, and the state the window shows.

The window (webapp.py) calls these methods from its own threads, so every public method takes the lock.
All Windows access comes in through `Deps`, so tests drive this with fakes.
"""
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from . import devices as device_pick
from .dsp import MAX_GAIN_DB, MIN_GAIN_DB

RETRY_S = 2.0            # between attempts to (re)open the devices while Loud should be running
QUIET_S = 2.5            # input silent this long while running: "play something in Spotify"
CHECK_S = 1.0            # routing, default output and Spotify checks


@dataclass
class Deps:
    list_devices: Callable[[], list]                 # [(endpoint_id, name)]
    default_output: Callable[[], Optional[str]]
    make_engine: Callable[..., Any]                  # (source, output, exclusive, loud_mode) -> Engine-like
    spotify_state: Callable[[list], Any]             # endpoint ids -> SpotifyState
    load_settings: Callable[[], dict]
    save_settings: Callable[[dict], None]
    keeper: Any = None                               # RouteKeeper, or None if Windows lacks per-app routing
    get_volume: Callable[[str], Optional[float]] = lambda _id: None
    set_volume: Callable[[str, float], None] = lambda _id, _level: None
    startup: Any = None                              # module-like: available(), is_enabled(), set_enabled(b)
    clock: Callable[[], float] = time.monotonic
    log: Callable[[str], None] = lambda _msg: None


def short_name(name):
    """'6 - 25G3ZM (AMD High Definition Audio Device)' -> '6 - 25G3ZM'."""
    return name.split(" (", 1)[0] if name else name


class Controller:
    def __init__(self, deps: Deps):
        self.d = deps
        self._lock = threading.RLock()
        s = deps.load_settings() or {}
        self.saved_source = s.get("source")
        self.exclusive = bool(s.get("exclusive", False))
        self.loud_mode = bool(s.get("loud_mode", False))
        self.gain_db = float(min(max(s.get("gain_db", 0.0), MIN_GAIN_DB), MAX_GAIN_DB))
        self.want_running = bool(s.get("autostart", False))
        self.window = s.get("window")                  # [x, y, width, height] or None
        self.engine = None
        self.closed = False                           # after close(): nothing may start or route again
        self.devices = []
        self.output = self.source = None
        self.problem = None                           # why Loud is not running although it should
        self._retry_at = 0.0
        self._next_check = 0.0
        self._quiet_since = None
        self._spotify = None
        if deps.keeper:
            self._guard(deps.keeper.restore_pending)   # left over from a crash or a close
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

    def _save(self, autostart=None):
        self.d.save_settings({"source": self.saved_source, "exclusive": self.exclusive, "loud_mode": self.loud_mode,
                              "gain_db": self.gain_db,
                              "autostart": self.want_running if autostart is None else autostart,
                              "window": self.window})

    def _pick_devices(self):
        self.devices = self._guard(self.d.list_devices) or []
        default = self._guard(self.d.default_output)
        self.output, self.source = device_pick.choose(self.devices, default, None, self.saved_source)

    def _name(self, ident):
        return dict(self.devices).get(ident, "")

    # ---- start / stop -----------------------------------------------------------------------------

    def _launch(self):
        if self.engine or self.closed:
            return
        self._retry_at = self.d.clock() + RETRY_S
        self._pick_devices()
        if not self.output:
            self.problem = "No playback devices found."
            return
        if not self.source:
            self.problem = "needs_device"
            return
        engine = self.d.make_engine(self.source, self.output, self.exclusive, self.loud_mode)
        engine.gain_db = self.gain_db
        try:
            engine.start()
        except Exception as e:
            self.problem = str(e)
            self.d.log(f"start failed: {e}")
            return
        self.engine, self.problem, self._quiet_since = engine, None, None
        if self.d.keeper:
            self._guard(self.d.keeper.engage, self.source)
        self.d.log(f"running: {engine.info}")

    def _halt(self):
        if self.engine:
            self.engine.stop()
            self.engine = None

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
            self.want_running = False
            self.problem = None
            self._halt()
            done = True
            if self.d.keeper:
                done = bool(self._guard(self.d.keeper.release))
            self._save()
            return done

    def close(self):
        """The window is closing: stop, but remember whether Loud was on for next time.
        Returns True when a restore is still owed (the caller starts the helper)."""
        with self._lock:
            was_on = self.want_running
            self.closed = True
            self.stop()
            self._save(autostart=was_on)
            return bool(self.d.keeper and self.d.keeper.restore_owed)

    # ---- controls ---------------------------------------------------------------------------------

    def set_gain(self, db):
        with self._lock:
            self.gain_db = round(min(max(float(db), MIN_GAIN_DB), MAX_GAIN_DB) * 2) / 2
            if self.engine:
                self.engine.gain_db = self.gain_db
            self._save()
            return self.gain_db

    def nudge(self, step):
        with self._lock:
            return self.set_gain(0.0 if step == 0 else self.gain_db + step)

    def set_loud_mode(self, on):
        with self._lock:
            self.loud_mode = bool(on)
            if self.engine:
                self.engine.loud_mode = self.loud_mode
            self._save()

    def set_exclusive(self, on):
        """Takes effect by reopening the devices if Loud is running."""
        with self._lock:
            self.exclusive = bool(on)
            self._save()
            if self.engine:
                self._halt()
                self._launch()

    def set_source(self, ident):
        with self._lock:
            if self.engine or ident not in dict(self.devices):
                return
            self.saved_source = ident
            self._pick_devices()
            self._save()

    def set_startup(self, on):
        with self._lock:
            if self.d.startup and self.d.startup.available():
                self._guard(self.d.startup.set_enabled, bool(on))

    def max_volume(self):
        with self._lock:
            if self.output:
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
                self._retry_at = now + RETRY_S
            if self.want_running and not self.engine and now >= self._retry_at:
                self._launch()
            if now >= self._next_check:
                self._next_check = now + CHECK_S
                self._periodic()

    def _periodic(self):
        default = self._guard(self.d.default_output)
        if self.engine and default and default != self.engine.output_id:
            self.d.log("Windows default output changed; moving Loud to it")
            self._halt()
            self._launch()
        elif not self.engine:
            self._pick_devices()
        if self.d.keeper:
            if self.engine:
                self._guard(self.d.keeper.tick)
            elif self.d.keeper.restore_owed:
                self._guard(self.d.keeper.restore_pending)
        self._spotify = self._guard(self.d.spotify_state, [i for i, _ in self.devices])

    # ---- what the window shows --------------------------------------------------------------------

    def snapshot(self):
        with self._lock:
            now = self.d.clock()
            in_peak = 0.0
            wave = []
            if self.engine:
                in_peak, _out, _red = self.engine.meters.take()
                wave = self.engine.meters.wave()
                if in_peak > 1e-4:
                    self._quiet_since = None
                elif self._quiet_since is None:
                    self._quiet_since = now
            phase, headline, pill, level = self._headline(now)
            volume = self._guard(self.d.get_volume, self.output) if self.output else None
            startup = self.d.startup
            return {
                "phase": phase, "headline": headline, "pill": pill, "pill_level": level,
                "running": self.engine is not None, "want_running": self.want_running,
                "gain_db": self.gain_db, "loud_mode": self.loud_mode, "exclusive": self.exclusive,
                "startup_available": bool(startup and startup.available()),
                "startup_on": bool(startup and startup.available() and self._guard(startup.is_enabled)),
                "plays_on": self._name(self.output) or "No output found",
                "source": self.source,
                "sources": [{"id": i, "name": n} for i, n in self.devices if i != self.output],
                "source_locked": self.engine is not None,
                "afterwards": self._afterwards(),
                "volume": volume,
                "wave": wave,
            }

    def _headline(self, now):
        """(phase, headline, pill, pill_level). Pill levels: ok, info, warn, bad."""
        sp = self._spotify
        if self.problem == "needs_device":
            return "needs_device", "Loud needs a second output", "Spotify needs somewhere silent to go", "bad"
        if self.engine:
            if sp is not None and not sp.running:
                return "waiting", "Waiting for Spotify", "Open Spotify and play a song", "info"
            if self._quiet_since is not None and now - self._quiet_since >= QUIET_S:
                return "ready", "Ready", "Play something in Spotify", "info"
            return "boosting", "Boosting Spotify", f"Spotify sent to {short_name(self._name(self.source))}", "ok"
        if self.want_running:
            reason = self.problem or "opening the audio devices"
            return "reconnecting", "Reconnecting", reason, "warn"
        if self.problem:
            return "off", "Loud is off", self.problem, "bad"
        if self.d.keeper and self.d.keeper.restore_owed:
            return "off", "Loud is off", "Spotify goes back to normal as soon as it opens", "info"
        return "off", "Loud is off", "Spotify plays normally", "info"

    def _afterwards(self):
        if not self.d.keeper:
            return "Set Spotify's output back to Default in Volume mixer"
        return f"Spotify goes back to {short_name(self._name(self.output)) or 'your speakers'}"
