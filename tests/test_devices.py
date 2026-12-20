import unittest

from loud.devices import choose, is_virtual

SPEAKERS = ("spk", "Speakers (Realtek(R) Audio)")
MONITOR = ("mon", "Desk Monitor (AMD High Definition Audio Device)")
CABLE = ("cab", "CABLE Input (VB-Audio Virtual Cable)")


class VirtualTests(unittest.TestCase):
    def test_recognises_virtual_devices(self):
        self.assertTrue(is_virtual(CABLE[1]))
        self.assertTrue(is_virtual("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)"))
        self.assertFalse(is_virtual(SPEAKERS[1]))
        self.assertFalse(is_virtual(MONITOR[1]))


class ChooseTests(unittest.TestCase):
    def test_no_physical_output_is_never_playable(self):
        self.assertIsNone(choose([CABLE], "cab")[0])
        self.assertIsNone(choose([], "gone")[0])

    def test_single_real_device_has_no_source(self):
        self.assertEqual(choose([SPEAKERS], "spk"), ("spk", None))

    def test_nothing_is_picked_automatically(self):
        self.assertEqual(choose([SPEAKERS, CABLE], "spk"), ("spk", None))
        self.assertEqual(choose([SPEAKERS, MONITOR, CABLE], "spk"), ("spk", None))
        self.assertEqual(choose([SPEAKERS, MONITOR], "spk"), ("spk", None))

    def test_windows_default_being_the_cable_does_not_make_it_the_output(self):
        self.assertEqual(choose([CABLE, SPEAKERS], "cab", None, "cab"), ("spk", "cab"))

    def test_saved_choices_win_when_still_present(self):
        self.assertEqual(choose([SPEAKERS, MONITOR, CABLE], "spk", "spk", "mon"), ("spk", "mon"))

    def test_chosen_device_missing_gives_no_source(self):
        self.assertEqual(choose([SPEAKERS, CABLE], "spk", None, "mon", MONITOR[1]), ("spk", None))

    def test_chosen_device_back_under_a_new_id_is_found_by_name(self):
        back = ("mon2", MONITOR[1])
        self.assertEqual(choose([SPEAKERS, CABLE, back], "spk", None, "mon", MONITOR[1]), ("spk", "mon2"))

    def test_name_is_only_used_for_a_real_choice(self):
        self.assertEqual(choose([SPEAKERS, MONITOR], "spk", None, None, MONITOR[1]), ("spk", None))

    def test_chosen_device_equal_to_output_gives_no_source(self):
        self.assertEqual(choose([SPEAKERS, CABLE], "spk", "spk", "spk"), ("spk", None))


if __name__ == "__main__":
    unittest.main()
