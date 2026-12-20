"""Optional 'start Reelgain when Windows starts', via the per-user Run registry key (no admin needed)."""
import sys
import winreg

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "Loud"


def available():
    """Only the packaged Reelgain.exe can register itself; a source checkout has no stable path to run."""
    return bool(getattr(sys, "frozen", False))


def command():
    return f'"{sys.executable}"'


def is_enabled(key=RUN_KEY, name=NAME, registry=winreg):
    try:
        with registry.OpenKey(registry.HKEY_CURRENT_USER, key) as k:
            return registry.QueryValueEx(k, name)[0] == command()
    except OSError:
        return False


def set_enabled(enabled, key=RUN_KEY, name=NAME, registry=winreg):
    if enabled:
        with registry.CreateKey(registry.HKEY_CURRENT_USER, key) as k:
            registry.SetValueEx(k, name, 0, registry.REG_SZ, command())
    else:
        try:
            access = registry.KEY_QUERY_VALUE | registry.KEY_SET_VALUE
            with registry.OpenKey(registry.HKEY_CURRENT_USER, key, 0, access) as k:
                if registry.QueryValueEx(k, name)[0] == command():
                    registry.DeleteValue(k, name)
        except FileNotFoundError:
            pass
