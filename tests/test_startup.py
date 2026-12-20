import unittest
from contextlib import nullcontext

from loud import startup

TEST_KEY = r"Software\LoudTests\Run"


class Registry:
    HKEY_CURRENT_USER, REG_SZ, KEY_QUERY_VALUE, KEY_SET_VALUE = 0, 1, 1, 2

    def __init__(self):
        self.values = {}

    def OpenKey(self, root, key, *args):
        return nullcontext(key)

    CreateKey = OpenKey

    def QueryValueEx(self, key, name):
        if (key, name) not in self.values:
            raise FileNotFoundError
        return self.values[key, name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[key, name] = value

    def DeleteValue(self, key, name):
        del self.values[key, name]


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()

    def test_off_by_default(self):
        self.assertFalse(startup.is_enabled(TEST_KEY, registry=self.registry))

    def test_enable_then_disable(self):
        startup.set_enabled(True, TEST_KEY, registry=self.registry)
        self.assertTrue(startup.is_enabled(TEST_KEY, registry=self.registry))
        startup.set_enabled(False, TEST_KEY, registry=self.registry)
        self.assertFalse(startup.is_enabled(TEST_KEY, registry=self.registry))

    def test_disable_when_never_enabled_is_harmless(self):
        startup.set_enabled(False, TEST_KEY, registry=self.registry)
        self.assertFalse(self.registry.values)

    def test_unrelated_entry_is_left_in_place(self):
        self.registry.values[TEST_KEY, "Loud"] = "elsewhere"
        startup.set_enabled(False, TEST_KEY, registry=self.registry)
        self.assertEqual(self.registry.values[TEST_KEY, "Loud"], "elsewhere")

    def test_command_quotes_the_path(self):
        self.assertTrue(startup.command().startswith('"') and startup.command().endswith('"'))

    def test_not_available_from_source(self):
        self.assertFalse(startup.available())


if __name__ == "__main__":
    unittest.main()
