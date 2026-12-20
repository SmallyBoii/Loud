"""Per-app output routing: the same setting as Windows Settings > Sound > Volume mixer > app > Output device.

Windows has no public API for it. This uses the internal IAudioPolicyConfigFactory that the Volume mixer
itself uses (the open-source EarTrumpet does the same). The interface changed shape in Windows 10 21H2, so
both IIDs are tried. Windows remembers the choice per app (by exe path) until it is cleared, which is why
Loud must always put it back: `clear` restores "Default".
"""
import ctypes
from ctypes import POINTER, byref, c_uint, c_void_p, c_wchar_p

from . import wasapi

_RENDER_INTERFACE = "{e6327cad-dcec-4949-ae8a-991e976a79d2}"
_MMDEVAPI_PREFIX = "\\\\?\\SWD#MMDEVAPI#"
_CLASS = "Windows.Media.Internal.AudioPolicyConfig"
_IIDS = ("{ab3d4648-e242-459f-b02f-541c70306324}",   # Windows 10 21H2 and later, Windows 11
         "{2a59116d-6c4f-45e0-a74f-707e3fef9258}")   # Windows 10 up to 21H1
_SET_SLOT, _GET_SLOT = 25, 26
E_RENDER, E_CONSOLE, E_MULTIMEDIA = 0, 0, 1


class RoutingError(Exception):
    pass


def to_interface_path(endpoint_id):
    return f"{_MMDEVAPI_PREFIX}{endpoint_id}#{_RENDER_INTERFACE}"


def from_interface_path(path):
    """Endpoint id from the path Windows returns; None for an empty path (the app follows the default)."""
    if not path:
        return None
    if path.upper().startswith(_MMDEVAPI_PREFIX.upper()):
        path = path[len(_MMDEVAPI_PREFIX):]
    return path.split("#", 1)[0]


class _HString:
    def __init__(self, text):
        self.handle = c_void_p()
        if text:
            hr = _combase.WindowsCreateString(c_wchar_p(text), c_uint(len(text)), byref(self.handle))
            if hr < 0:
                raise RoutingError(f"WindowsCreateString failed (0x{hr & 0xFFFFFFFF:08X})")

    def close(self):
        if self.handle:
            _combase.WindowsDeleteString(self.handle)
            self.handle = c_void_p()


_combase = ctypes.WinDLL("combase") if hasattr(ctypes, "WinDLL") else None
if _combase is not None:
    _combase.WindowsGetStringRawBuffer.restype = c_wchar_p
    _combase.WindowsGetStringRawBuffer.argtypes = [c_void_p, POINTER(c_uint)]
    _combase.WindowsDeleteString.argtypes = [c_void_p]


class PolicyConfig:
    """Thin wrapper over the factory. Create it on a thread where COM is initialised."""

    def __init__(self):
        wasapi.init_com()
        name = _HString(_CLASS)
        try:
            for iid in _IIDS:
                ptr = c_void_p()
                hr = _combase.RoGetActivationFactory(name.handle, byref(wasapi.GUID(iid)), byref(ptr))
                if hr >= 0 and ptr:
                    self._iface = wasapi._Iface(ptr)
                    return
            raise RoutingError("this version of Windows does not expose per-app output routing")
        finally:
            name.close()

    def get(self, pid, role=E_MULTIMEDIA):
        """Endpoint id the app with this process id is routed to, or None if it follows the default."""
        out = c_void_p()
        try:
            self._iface._m(_GET_SLOT, c_uint, c_uint, c_uint, POINTER(c_void_p))(pid, E_RENDER, role, byref(out))
        except OSError as e:
            raise RoutingError(f"reading the app's output failed ({wasapi.explain(e)})") from e
        if not out:
            return None
        try:
            length = c_uint()
            text = _combase.WindowsGetStringRawBuffer(out, byref(length))
            return from_interface_path(text)
        finally:
            _combase.WindowsDeleteString(out)

    def get_routes(self, pid):
        return self.get(pid), self.get(pid, E_CONSOLE)

    def set_routes(self, pid, routes):
        # The music and console roles can have different destinations.
        for role, endpoint_id in zip((E_MULTIMEDIA, E_CONSOLE), routes):
            path = _HString(to_interface_path(endpoint_id) if endpoint_id else None)
            try:
                self._iface._m(_SET_SLOT, c_uint, c_uint, c_uint, c_void_p)(pid, E_RENDER, role, path.handle)
            except OSError as e:
                raise RoutingError(f"changing the app's output failed ({wasapi.explain(e)})") from e
            finally:
                path.close()

    def set(self, pid, endpoint_id):
        self.set_routes(pid, (endpoint_id, endpoint_id))

    def close(self):
        self._iface.release()
