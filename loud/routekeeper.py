"""Sends Spotify to Loud's silent input while Loud runs, and always puts it back afterwards.

Windows remembers an app's output by its exe path, even after the app closes. So a route left behind means
Spotify is silent the next time it starts. The rule here: whatever Loud changes, Loud changes back.

  engage(source)  remember Spotify's current output, write a marker file, route Spotify to `source`
  tick()          keep it routed (Spotify restarted, or someone changed it in the Volume mixer)
  release()       put the remembered output back; if Spotify is not running it cannot be done yet, so the
                  marker stays and `restore_pending()` finishes the job once Spotify is back
  restore_pending()  run at start-up and by the helper: finish a restore left over from a close or a crash

All Windows access is passed in: `policy` (get/set per process), `pids` (Spotify's process ids) and
`marker` (load/save/clear of a small JSON file), so the tests run on fakes.
"""
import json
import os


class MarkerFile:
    r"""The 'Spotify is routed by Loud' note in %APPDATA%\\Loud\\route.json."""

    def __init__(self, path):
        self.path = path

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.loads(f.read(65537))
            if not isinstance(data, dict) or not isinstance(data.get("source"), str) or not data["source"]:
                return None
            if any(data.get(k) is not None and not isinstance(data[k], str)
                   for k in ("previous", "previous_console", "via", "via_console")):
                return None
            return data
        except (FileNotFoundError, ValueError, RecursionError):
            return None

    def save(self, data):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def clear(self):
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


class RouteKeeper:
    def __init__(self, policy, pids, marker, log=None):
        self._policy = policy
        self._pids = pids
        self._marker = marker
        self._log = log or (lambda msg: None)
        self.source = None
        self._active_marker = None

    def close(self):
        self._policy.close()

    def _audio_pid(self, pids: tuple[int, ...] | None = None):
        for pid in self._pids() if pids is None else pids:
            try:
                return pid, self._policy.get_routes(pid)
            except Exception:
                continue
        return None, None

    @staticmethod
    def _target(marker: dict, current: tuple) -> tuple:
        # Older versions recorded only one role.
        previous = marker.get("previous")
        saved = previous, marker.get("previous_console", previous)
        # A device switch can stop between the two Windows writes. Each role may
        # still be on its old temporary input, or already be on the new one.
        return tuple(old if actual == marker["source"] or (actual and actual == marker.get(key))
                     else actual for old, actual, key in zip(saved, current, ("via", "via_console")))

    def engage(self, source):
        self.source = source
        self._active_marker = None
        return self.tick()

    def tick(self, pids: tuple[int, ...] | None = None):
        if self.source is None:
            return False
        pid, routes = self._audio_pid(pids)
        if pid is None:
            # There is no route to remember until Spotify opens its audio session.
            return False
        if self._active_marker is None:
            pending = self._marker.load()
            previous = self._target(pending, routes) if pending else routes
            music, console = (None if r == self.source else r for r in previous)
            marker = {"source": self.source, "previous": music, "previous_console": console}
            for key, actual, old in zip(("via", "via_console"), routes, previous):
                if actual != old and actual != self.source:
                    marker[key] = actual
            # Persist before either role is changed, including when a partial write might fail.
            self._marker.save(marker)
            self._active_marker = marker
        target = (self.source, self.source)
        if routes != target:
            self._policy.set_routes(pid, target)
            self._log("routed Spotify to Loud's input")
        if "via" in self._active_marker or "via_console" in self._active_marker:
            if routes != target and self._policy.get_routes(pid) != target:
                return False
            marker = {k: v for k, v in self._active_marker.items() if k not in ("via", "via_console")}
            self._marker.save(marker)
            self._active_marker = marker
        return True

    def release(self):
        self.source = None
        self._active_marker = None
        return self.restore_pending()

    def restore_pending(self):
        if self.source is not None:
            return False
        pending = self._marker.load()
        if pending is None:
            return True
        pid, current = self._audio_pid()
        if pid is None:
            return False
        # A newer manual choice in Volume mixer takes precedence, independently per role.
        target = self._target(pending, current)
        if current != target:
            self._policy.set_routes(pid, target)
            if self._policy.get_routes(pid) != target:
                return False
        self._marker.clear()
        self._log("restored Spotify output")
        return True

    @property
    def restore_owed(self):
        return self.source is None and self._marker.load() is not None
