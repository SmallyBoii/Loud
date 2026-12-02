"""Loud's window: the HTML page in loud/ui shown in a WebView2 window (pywebview), driven by the Controller.

Threads:
  main      the window (WinForms, STA). Never touches the audio code.
  worker    one MTA thread that owns the Controller: every call from the page, the hotkeys and the 10 Hz tick
            run here, one at a time, so COM objects and the engine are only used from one place.
  hotkeys   Ctrl+Alt+PageUp / PageDown / 0 from any window.
"""
import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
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

TITLE = "Loud"
DEFAULT_SIZE = (920, 575)
MIN_SIZE = (760, 520)
TICK_S = 0.1
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, WM_HOTKEY = 0x1, 0x2, 0x4000, 0x0312
HOTKEYS = {1: (0x21, 1.0), 2: (0x22, -1.0), 3: (0x30, 0)}     # PageUp, PageDown, 0


# ---- settings ---------------------------------------------------------------------------------------

def load_settings():
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, SETTINGS_PATH)
    except OSError as e:
        log.warning("could not save settings: %s", e)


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


def on_screen(rect):
    """True if a saved [x, y, w, h] still overlaps the visible desktop by a usable amount."""
    if not rect or len(rect) != 4:
        return False
    user32 = ctypes.windll.user32
    left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)        # SM_XVIRTUALSCREEN, SM_Y...
    width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    x, y, w, h = rect
    return (w >= MIN_SIZE[0] and h >= MIN_SIZE[1] and x + 120 > left and y >= top - 10
            and x + w - 120 < left + width and y + 40 < top + height)


def spawn_restore_helper():
    """Start a hidden `Loud --restore-route`: it waits for Spotify and puts it back on its normal output."""
    if getattr(sys, "frozen", False):
        args = [sys.executable, "--restore-route"]
    else:
        args = [sys.executable, "-m", "loud", "--restore-route"]
    try:
        subprocess.Popen(args, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
                         close_fds=True)
        log.info("Spotify is closed; started the restore helper")
    except OSError as e:
        log.warning("could not start the restore helper: %s", e)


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

    def snapshot(self):
        return self._run(lambda c: c.snapshot())

    def start(self):
        return self._run(lambda c: (c.start(), c.snapshot())[1])

    def stop(self):
        return self._run(lambda c: (c.stop(), c.snapshot())[1])

    def set_gain(self, db):
        return self._run(lambda c: c.set_gain(float(db)))

    def set_dense(self, on):
        self._run(lambda c: c.set_dense(bool(on)))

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
        self._pool = ThreadPoolExecutor(max_workers=1, initializer=wasapi.init_com, thread_name_prefix="loud-worker")
        self._stop = threading.Event()
        self._ticking = True
        self.controller = self._pool.submit(self._make).result()
        threading.Thread(target=self._ticker, name="loud-tick", daemon=True).start()

    @staticmethod
    def _make():
        keeper = None
        try:
            keeper = RouteKeeper(routing.PolicyConfig(), spotify.spotify_pids, MarkerFile(ROUTE_MARKER_PATH),
                                 log=log.info)
        except routing.RoutingError as e:
            log.warning("automatic routing unavailable: %s", e)
        deps = Deps(
            list_devices=wasapi.list_render_endpoints, default_output=wasapi.default_render_endpoint_id,
            make_engine=lambda src, out, excl, dense: Engine(src, out, exclusive=excl, dense=dense),
            spotify_state=spotify.check, load_settings=load_settings, save_settings=save_settings, keeper=keeper,
            get_volume=wasapi.get_endpoint_volume, set_volume=wasapi.set_endpoint_volume, startup=startup,
            log=log.info)
        return Controller(deps)

    def run(self, fn, timeout=10.0):
        if self._stop.is_set():
            return None
        return self._pool.submit(fn, self.controller).result(timeout)

    def _ticker(self):
        while not self._stop.wait(TICK_S):
            if not self._ticking:
                continue
            try:
                self._pool.submit(lambda: self.controller.tick()).result(5.0)
            except Exception:
                log.exception("tick failed")

    def stop_ticking(self):
        self._ticking = False

    def shutdown(self):
        self._stop.set()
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
    logging.basicConfig(filename=LOG_PATH, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("Loud %s", __version__)
    _mutex, already = helper.hold_mutex(helper.APP_MUTEX)
    if already:
        bring_existing_window_forward()
        return

    worker = Worker()
    controller = worker.controller
    dark = windows_is_dark()
    rect = controller.window if on_screen(controller.window) else None
    x, y, w, h = rect if rect else (None, None, *DEFAULT_SIZE)
    window = webview.create_window(
        TITLE, url=ui_file(), js_api=Api(worker.run), width=w, height=h, x=x, y=y, min_size=MIN_SIZE,
        resizable=True, background_color="#1d1f24" if dark else "#f3f3f3", text_select=False)

    def on_shown():
        try:
            dark_title_bar(window.native.Handle.ToInt64(), dark)
        except Exception:
            log.exception("title bar theme")

    def on_closing():
        worker.stop_ticking()
        try:
            worker.run(lambda c: c.remember_window(window.x, window.y, window.width, window.height))
            if worker.run(lambda c: c.close()):
                spawn_restore_helper()
        except Exception:
            log.exception("closing")

    window.events.shown += on_shown
    window.events.closing += on_closing
    start_hotkeys(worker)
    webview.start(gui="edgechromium", private_mode=True)
    worker.shutdown()
