import os
import tempfile
import unittest

from loud.routekeeper import MarkerFile, RouteKeeper


class FakePolicy:
    """Windows' per-app routing: only the audio pid is accepted, and the route is kept per app, like Windows
    keeps it per exe path (it survives Spotify restarting with a new pid)."""

    def __init__(self, route=None):
        self.route = route
        self.audio_pid = 100
        self.sets = []

    def get(self, pid):
        if pid != self.audio_pid:
            raise OSError("E_INVALIDARG")
        return self.route

    def set(self, pid, endpoint):
        if pid != self.audio_pid:
            raise OSError("E_INVALIDARG")
        self.route = endpoint
        self.sets.append(endpoint)


class FakeMarker:
    def __init__(self):
        self.data = None

    def load(self):
        return dict(self.data) if self.data else None

    def save(self, data):
        self.data = dict(data)

    def clear(self):
        self.data = None


def keeper(route=None, running=True):
    policy, marker = FakePolicy(route), FakeMarker()
    state = {"pids": [7, 100, 8] if running else []}
    return RouteKeeper(policy, lambda: state["pids"], marker), policy, marker, state


class RouteKeeperTests(unittest.TestCase):
    def test_engage_routes_the_audio_process_and_release_puts_default_back(self):
        k, policy, marker, _ = keeper()
        self.assertTrue(k.engage("cable"))
        self.assertEqual(policy.route, "cable")
        self.assertIsNotNone(marker.data)
        self.assertTrue(k.release())
        self.assertIsNone(policy.route)
        self.assertIsNone(marker.data)

    def test_a_custom_previous_output_is_restored(self):
        k, policy, _, _ = keeper(route="usb-dac")
        k.engage("cable")
        k.release()
        self.assertEqual(policy.route, "usb-dac")

    def test_left_over_manual_route_to_the_source_is_not_restored(self):
        # The old Loud made you route Spotify to the silent input by hand; restoring that would keep it silent.
        k, policy, _, _ = keeper(route="cable")
        k.engage("cable")
        k.release()
        self.assertIsNone(policy.route)

    def test_spotify_closed_before_release_restores_once_it_is_back(self):
        k, policy, marker, state = keeper()
        k.engage("cable")
        state["pids"] = []
        self.assertFalse(k.release())
        self.assertEqual(policy.route, "cable")        # Windows still remembers it
        self.assertTrue(k.restore_owed)
        state["pids"] = [9, 100]                        # Spotify started again
        self.assertTrue(k.restore_pending())
        self.assertIsNone(policy.route)
        self.assertIsNone(marker.data)

    def test_crash_recovery_from_marker_only(self):
        k, policy, marker, _ = keeper()
        k.engage("cable")
        fresh = RouteKeeper(policy, lambda: [100], marker)   # Loud restarted after a crash
        self.assertTrue(fresh.restore_pending())
        self.assertIsNone(policy.route)

    def test_engage_after_crash_keeps_the_original_previous(self):
        k, policy, marker, _ = keeper(route="usb-dac")
        k.engage("cable")
        again = RouteKeeper(policy, lambda: [100], marker)
        again.engage("cable")                                  # current route is 'cable' now
        again.release()
        self.assertEqual(policy.route, "usb-dac")

    def test_tick_reapplies_after_the_user_or_spotify_changes_it(self):
        k, policy, _, _ = keeper()
        k.engage("cable")
        policy.route = None
        self.assertTrue(k.tick())
        self.assertEqual(policy.route, "cable")

    def test_spotify_not_running_yet_is_routed_when_it_appears(self):
        k, policy, _, state = keeper(running=False)
        self.assertFalse(k.engage("cable"))
        self.assertEqual(policy.sets, [])
        state["pids"] = [100]
        self.assertTrue(k.tick())
        self.assertEqual(policy.route, "cable")

    def test_tick_does_nothing_when_not_engaged(self):
        k, policy, _, _ = keeper()
        self.assertFalse(k.tick())
        self.assertEqual(policy.sets, [])

    def test_nothing_owed_without_marker(self):
        k, policy, _, _ = keeper()
        self.assertTrue(k.restore_pending())
        self.assertEqual(policy.sets, [])


class MarkerFileTests(unittest.TestCase):
    def test_round_trip_and_garbage(self):
        with tempfile.TemporaryDirectory() as d:
            m = MarkerFile(os.path.join(d, "sub", "route.json"))
            self.assertIsNone(m.load())
            m.save({"source": "x", "previous": None})
            self.assertEqual(m.load(), {"source": "x", "previous": None})
            with open(m.path, "w") as f:
                f.write("{not json")
            self.assertIsNone(m.load())
            m.clear()
            m.clear()
            self.assertIsNone(m.load())


if __name__ == "__main__":
    unittest.main()


class HelperTests(unittest.TestCase):
    def test_helper_waits_for_spotify_then_restores(self):
        from loud.helper import wait_and_restore
        k, policy, _, state = keeper()
        k.engage("cable")
        state["pids"] = []
        k.release()
        polls = []

        def sleep(_):
            polls.append(1)
            if len(polls) == 3:
                state["pids"] = [100]
        self.assertEqual(wait_and_restore(k, lambda: False, sleep), "restored")
        self.assertIsNone(policy.route)
        self.assertEqual(len(polls), 3)

    def test_helper_steps_aside_when_loud_opens_again(self):
        from loud.helper import wait_and_restore
        k, policy, _, state = keeper()
        k.engage("cable")
        state["pids"] = []
        k.release()
        self.assertEqual(wait_and_restore(k, lambda: True, lambda _: None), "app")
        self.assertEqual(policy.route, "cable")
