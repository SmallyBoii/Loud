"""Reelgain's window: the HTML page in loud/ui shown in a WebView2 window (pywebview), driven by the Controller.

Threads:
  main      the window (WinForms, STA). Never touches the audio code.
  worker    one MTA thread that owns the Controller: every call from the page, the hotkeys and the 10 Hz tick
            run here, one at a time, so COM objects and the engine are only used from one place.
  hotkeys   Ctrl+Alt+PageUp / PageDown / 0 from any window.
"""
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import subprocess
import sys
import threading
import time
import webbrowser
import winreg
from concurrent.futures import ThreadPoolExecutor
from ctypes import byref, wintypes

from . import devices as device_pick, helper, routing, spotify, startup, wasapi
from . import __version__
from .config import DATA_DIR, LOG_PATH, ROUTE_MARKER_PATH, SETTINGS_PATH
from .controller import Controller, Deps
from .engine import Engine
from .routekeeper import MarkerFile, RouteKeeper

log = logging.getLogger("loud")

TITLE = "Reelgain"
DEFAULT_SIZE = (1056, 689)
MIN_SIZE = (760, 520)
TICK_S = 0.1
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, WM_HOTKEY = 0x1, 0x2, 0x4000, 0x0312
HOTKEYS = {1: (0x21, 1.0), 2: (0x22, -1.0), 3: (0x30, 0)}     # PageUp, PageDown, 0


# ---- settings ---------------------------------------------------------------------------------------

def load_settings(path=SETTINGS_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read(65537)
            data = json.loads(raw) if len(raw) <= 65536 else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def save_settings(data, path=SETTINGS_PATH):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, allow_nan=False)
        os.replace(tmp, path)
        return True
    except (OSError, ValueError) as e:
        log.warning("could not save settings: %s", e)
        return False


class SettingsWriter:
    """Apply slider changes immediately, coalesce disk writes on the controller thread."""

    def __init__(self, write, clock):
        self.write, self.clock = write, clock
        self.pending = None
        self.last_run_choice = None
        self.due = 0

    def queue(self, data):
        if self.pending is None:
            self.due = self.clock() + 0.3
        self.pending = data
        if data.get("autostart") != self.last_run_choice:
            self.last_run_choice = data.get("autostart")
            self.flush(force=True)

    def flush(self, force=False):
        if self.pending is not None and (force or self.clock() >= self.due):
            if self.write(self.pending):
                self.pending = None
            else:
                self.due = self.clock() + 2.0


# ---- Windows bits -----------------------------------------------------------------------------------

def windows_is_dark():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def dark_title_bar(hwnd, dark):
    """Match the title bar to the Windows theme (DWMWA_USE_IMMERSIVE_DARK_MODE)."""
    value = ctypes.c_int(1 if dark else 0)
    try:
        ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, byref(value), ctypes.sizeof(value))
    except OSError:
        pass


def window_geometry(rect, metrics, dpi: int):
    """Use logical pixels, as required by the WebView host, including at 200%."""
    width, height, left, top, across, down = (
        round(metrics(i) * 96 / max(96, dpi)) for i in (0, 1, 76, 77, 78, 79))
    available = min(width * .94, height * .8 * 1.6)
    scale = min(1.0, available / DEFAULT_SIZE[0], height * .8 / DEFAULT_SIZE[1])
    initial = tuple(round(n * scale) for n in DEFAULT_SIZE)
    minimum = tuple(min(a, b) for a, b in zip(MIN_SIZE, initial))
    if rect:
        x, y, w, h = rect
        if (minimum[0] <= w <= across and minimum[1] <= h <= down and
                x + 120 > left and y >= top - 10 and x + w - 120 < left + across and y + 40 < top + down):
            return (x, y, w, h), minimum
    return (None, None, *initial), minimum


def spawn_restore_helper(popen=subprocess.Popen, env=os.environ):
    """Start a hidden `Reelgain --restore-route`: it waits for Spotify and puts it back on its normal output."""
    if getattr(sys, "frozen", False):
        args = [sys.executable, "--restore-route"]
    else:
        args = [sys.executable, "-m", "loud", "--restore-route"]
    try:
        # A helper outlives the original one-file extraction directory.
        popen(args, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
              env={**env, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, close_fds=True)
        log.info("Spotify is closed; started the restore helper")
    except OSError as e:
        log.warning("could not start the restore helper: %s", e)


def page_content(path):
    # A self-contained page needs no local HTTP server or port.
    with open(path, encoding="utf-8") as page:
        html = page.read()
    for asset in ("deck.css", "deck.js"):
        with open(os.path.join(os.path.dirname(path), asset), encoding="utf-8") as source:
            html = html.replace("/* " + asset + " */", source.read())
    return html


def ui_file():
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "loud", "ui", "index.html")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "index.html")


# ---- the bridge the page calls ----------------------------------------------------------------------

class Api:
    """Methods the page can call (window.pywebview.api.*). Private names are not exposed."""

    def __init__(self, run):
        self._run = run     # run(fn) executes fn(controller) on the worker thread and returns its result

    def snapshot(self, history=False):
        return self._run(lambda c: c.snapshot(bool(history)))

    def set_finish(self, finish):
        self._run(lambda c: c.set_finish(finish))

    def set_motion(self, choice):
        self._run(lambda c: c.set_motion(choice))

    def start(self):
        return self._run(lambda c: (c.start(), c.snapshot(False))[1])

    def stop(self):
        return self._run(lambda c: (c.stop(), c.snapshot(False))[1])

    def set_gain(self, db):
        return self._run(lambda c: c.set_gain(float(db)))

    def set_dense(self, on):
        self._run(lambda c: c.set_dense(bool(on)))

    def set_max(self, on):
        self._run(lambda c: c.set_max(bool(on)))

    def set_exclusive(self, on):
        self._run(lambda c: c.set_exclusive(bool(on)))

    def set_startup(self, on):
        self._run(lambda c: c.set_startup(bool(on)))

    def set_source(self, ident):
        self._run(lambda c: c.set_source(str(ident)))

    def max_volume(self):
        self._run(lambda c: c.max_volume())

    def open_cable_page(self):
        webbrowser.open(device_pick.CABLE_URL)     # a fixed address, never one from the page


class Worker:
    """Owns the Controller on one MTA thread."""

    def __init__(self):
        self._settings = SettingsWriter(save_settings, time.monotonic)
        self._pool = ThreadPoolExecutor(max_workers=1, initializer=wasapi.init_com, thread_name_prefix="loud-worker")
        self._stop = threading.Event()
        self._ticking = True
        self.controller = self._pool.submit(self._make).result()
        threading.Thread(target=self._ticker, name="loud-tick", daemon=True).start()

    def _make(self):
        keeper = None
        try:
            keeper = RouteKeeper(routing.PolicyConfig(), spotify.spotify_pids, MarkerFile(ROUTE_MARKER_PATH),
                                 log=log.info)
        except routing.RoutingError as e:
            log.warning("automatic routing unavailable: %s", e)
        deps = Deps(
            list_devices=wasapi.list_render_endpoints, default_output=wasapi.default_render_endpoint_id,
            make_engine=lambda src, out, excl, dense: Engine(src, out, exclusive=excl, dense=dense),
            spotify_state=spotify.check, load_settings=load_settings, save_settings=self._settings.queue, keeper=keeper,
            get_volume=wasapi.get_endpoint_volume, set_volume=wasapi.set_endpoint_volume, startup=startup,
            log=log.info)
        return Controller(deps)

    def run(self, fn, timeout=10.0):
        if self._stop.is_set():
            return None
        return self._pool.submit(fn, self.controller).result(timeout)

    def _tick(self):
        self._settings.flush()
        self.controller.tick()

    def _ticker(self):
        while not self._stop.wait(TICK_S):
            if not self._ticking:
                continue
            try:
                self._pool.submit(self._tick).result(5.0)
            except Exception:
                log.exception("tick failed")

    def stop_ticking(self):
        self._ticking = False

    def shutdown(self):
        self._stop.set()
        def finish():
            try:
                pending = self.controller.close()
                self._settings.flush(force=True)
                if self.controller.d.keeper:
                    self.controller.d.keeper.close()
                return pending
            finally:
                wasapi.release_com()
        try:
            return self._pool.submit(finish).result()
        finally:
            self._pool.shutdown(wait=True)


def start_hotkeys(worker):
    def loop():
        user32 = ctypes.windll.user32
        for ident, (vk, _) in HOTKEYS.items():
            if not user32.RegisterHotKey(None, ident, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, vk):
                log.warning("hotkey %s is taken by another app", ident)
        msg = wintypes.MSG()
        while user32.GetMessageW(byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in HOTKEYS:
                step = HOTKEYS[msg.wParam][1]
                try:
                    worker.run(lambda c: c.nudge(step))
                except Exception:
                    log.exception("hotkey failed")
    threading.Thread(target=loop, name="loud-hotkeys", daemon=True).start()


def bring_existing_window_forward():
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, TITLE)
    if hwnd:
        user32.ShowWindow(hwnd, 9)          # SW_RESTORE
        user32.SetForegroundWindow(hwnd)


def main():
    import webview      # imported here so the restore helper never loads the window toolkit

    os.makedirs(DATA_DIR, exist_ok=True)
    logging.basicConfig(handlers=[RotatingFileHandler(LOG_PATH, maxBytes=1_048_576,
                                                    backupCount=2, encoding="utf-8")],
                        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("Reelgain %s", __version__)
    _mutex, already = helper.hold_mutex(helper.APP_MUTEX)
    if already:
        bring_existing_window_forward()
        return

    worker = Worker()
    try:
        _show(webview, worker)
    finally:
        _finish(worker, _mutex, helper.close_mutex, spawn_restore_helper)


def _finish(worker, mutex, release, spawn):
    # The helper yields to an open app. Drop our mutex before starting it.
    try:
        pending = worker.shutdown()
    finally:
        release(mutex)
    if pending:
        spawn()


def _show(webview, worker):
    controller = worker.controller
    dark = windows_is_dark()
    user32 = ctypes.windll.user32
    (x, y, w, h), minimum = window_geometry(
        controller.window, user32.GetSystemMetrics, user32.GetDpiForSystem())
    window = webview.create_window(
        TITLE, html=page_content(ui_file()), js_api=Api(worker.run), width=w, height=h, x=x, y=y, min_size=minimum,
        resizable=True, background_color="#401d26", text_select=False)

    def on_shown():
        try:
            dark_title_bar(window.native.Handle.ToInt64(), dark)
        except Exception:
            log.exception("title bar theme")

    def on_closing():
        worker.stop_ticking()
        try:
            worker.run(lambda c: c.remember_window(window.x, window.y, window.width, window.height))
            worker.run(lambda c: c.close())
        except Exception:
            log.exception("closing")

    window.events.shown += on_shown
    window.events.closing += on_closing
    start_hotkeys(worker)
    webview.start(gui="edgechromium", private_mode=True)
