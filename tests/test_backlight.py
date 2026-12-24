import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_support  # noqa: F401  (adds src to the path)
from ai_usage_dashboard import backlight


class BacklightCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def device(self, name, kind="raw", maximum=255):
        path = self.root / name
        path.mkdir()
        for item, value in (("type", kind), ("max_brightness", maximum), ("brightness", 0)):
            (path / item).write_text(f"{value}\n")
        (path / "bl_power").write_text("0\n")
        return path

    def value(self, path, name="brightness"):
        return int((path / name).read_text())

    def test_levels_off_and_restore(self):
        path = self.device("panel")
        light = backlight.Backlight(path, 100, 65)
        light.normal()
        self.assertEqual(self.value(path), 255)
        light.dim()
        self.assertEqual(self.value(path), 166)
        light.off()
        self.assertEqual((self.value(path), self.value(path, "bl_power")), (0, 4))
        light.normal()
        self.assertEqual((self.value(path), self.value(path, "bl_power")), (255, 0))

    def test_levels_are_at_least_one(self):
        light = backlight.Backlight(self.device("panel", maximum=1), 1, 1)
        self.assertEqual((light.normal_level, light.dim_level), (1, 1))

    def test_write_that_does_not_take_raises(self):
        light = backlight.Backlight(self.device("panel"))
        with mock.patch.object(backlight, "_read", return_value="7"):
            with self.assertRaises(OSError):
                light.normal()

    def test_missing_bl_power_is_skipped(self):
        path = self.device("panel")
        (path / "bl_power").unlink()
        backlight.Backlight(path).off()
        self.assertEqual(self.value(path), 0)

    def test_discovery(self):
        with self.assertRaises(OSError):
            backlight.discover("auto", self.root)
        first = self.device("a")
        self.device("p", kind="platform")
        self.assertEqual(backlight.discover("auto", self.root), first)
        self.device("b", kind="firmware")
        with self.assertRaises(OSError):
            backlight.discover("auto", self.root)
        self.assertEqual(backlight.discover("b", self.root), self.root / "b")
        for name in ("..", "missing", "a/b"):
            with self.subTest(name=name), self.assertRaises(OSError):
                backlight.discover(name, self.root)


if __name__ == "__main__":
    unittest.main()
