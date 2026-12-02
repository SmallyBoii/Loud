"""`Loud.exe --restore-route`: the hidden helper started when Loud closes while Spotify is closed.

Windows only lets Loud put Spotify back on its normal output while Spotify is running, so this waits for
Spotify to start, restores it, and exits. It also exits as soon as Loud's window opens again (the window
takes over) or when nothing is owed any more. No window, no network, nothing else.
"""
import ctypes
import logging
import os
import time

from . import routing, spotify, wasapi
from .config import DATA_DIR, LOG_PATH, ROUTE_MARKER_PATH
from .routekeeper import MarkerFile, RouteKeeper

APP_MUTEX = "Local\\Loud.App"
HELPER_MUTEX = "Local\\Loud.RestoreHelper"
POLL_S = 0.5
ERROR_ALREADY_EXISTS = 183
SYNCHRONIZE = 0x00100000

log = logging.getLogger("loud")


def hold_mutex(name):
    """Create a named mutex. Returns (handle, already_existed)."""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, name)
    return handle, kernel32.GetLastError() == ERROR_ALREADY_EXISTS


def exists(name):
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return True
    return False


def wait_and_restore(keeper, app_running, sleep=time.sleep):
    """Loop until the restore is done or Loud's window is back. Returns why it stopped."""
    while True:
        if app_running():
            return "app"
        if keeper.restore_pending():
            return "restored"
        sleep(POLL_S)


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    logging.basicConfig(filename=LOG_PATH, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _handle, running = hold_mutex(HELPER_MUTEX)
    if running:
        return
    wasapi.init_com()
    try:
        keeper = RouteKeeper(routing.PolicyConfig(), spotify.spotify_pids, MarkerFile(ROUTE_MARKER_PATH),
                             log=log.info)
    except routing.RoutingError as e:
        log.warning("restore helper: %s", e)
        return
    log.info("restore helper: %s", wait_and_restore(keeper, lambda: exists(APP_MUTEX)))
