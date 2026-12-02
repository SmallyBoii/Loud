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
    """The 'Spotify is routed by Loud' note in %APPDATA%\\Loud\\route.json."""

    def __init__(self, path):
        self.path = path

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) and "source" in data else None
        except (OSError, ValueError):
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
        self.source = None          # set while engaged

    # -- finding Spotify's audio process -------------------------------------------------------

    def _audio_pid(self):
        """(pid, current_route) of the Spotify process Windows tracks audio routing for, or (None, None).

        Windows only accepts the process that has opened audio; for the others the call fails, which is
        how this one is told apart. A Spotify that has just started may have none yet."""
        for pid in self._pids():
            try:
                return pid, self._policy.get(pid)
            except Exception:
                continue
        return None, None

    # -- the four operations -------------------------------------------------------------------

    def engage(self, source):
        """Route Spotify to `source` now (or as soon as it runs). Returns True if Spotify was routed."""
        pending = self._marker.load()
        pid, current = self._audio_pid()
        previous = pending["previous"] if pending else current
        if previous == source:
            previous = None        # never 'restore' Spotify onto the silent input
        self._marker.save({"source": source, "previous": previous})
        self.source = source
        return self._apply(pid, current)

    def tick(self):
        """Call about once a second while engaged. Returns True if Spotify is routed to the source."""
        if self.source is None:
            return False
        pid, current = self._audio_pid()
        return self._apply(pid, current)

    def _apply(self, pid, current):
        if pid is None:
            return False
        if current != self.source:
            self._policy.set(pid, self.source)
            self._log(f"routed Spotify (pid {pid}) to Loud's input")
        return True

    def release(self):
        """Put Spotify back. Returns True when done, False when Spotify is not running (restore pending)."""
        self.source = None
        return self.restore_pending()

    def restore_pending(self):
        """Finish a restore if one is owed. Returns True if nothing is owed any more."""
        pending = self._marker.load()
        if pending is None:
            return True
        pid, current = self._audio_pid()
        if pid is None:
            return False
        target = pending.get("previous")
        if current != target:
            self._policy.set(pid, target)
        self._marker.clear()
        self._log(f"put Spotify (pid {pid}) back on {'Default' if target is None else 'its previous output'}")
        return True

    @property
    def restore_owed(self):
        return self.source is None and self._marker.load() is not None
