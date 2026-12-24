import errno
import json
import os
import socket
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

import test_support  # noqa: F401  (adds src to the path)
from ai_usage_dashboard import display
from ai_usage_dashboard.__main__ import main
from ai_usage_dashboard.config import DisplayConfig

DIM = 30 * 60
OFF = 45 * 60
POLICY = DisplayConfig()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeBacklight:
    def __init__(self):
        self.level = None
        self.failing = set()
        self.calls = []

    def configure(self, normal_percent, dim_percent):
        self.percents = (normal_percent, dim_percent)

    def _set(self, level):
        self.calls.append(level)
        if level in self.failing:
            raise OSError("synthetic write failure")
        self.level = level

    def normal(self):
        self._set("normal")

    def dim(self):
        self._set("dim")

    def off(self):
        self._set("off")


class FakeTouch:
    def __init__(self):
        self.contacts = 0
        self.pending = []
        self.grabbed = False
        self.closed = False
        self.on_grab = None
        self.broken = False
        self.grab_error = None
        self.history = []
        self.read_fd, self.write_fd = os.pipe()

    def fileno(self):
        return self.read_fd

    def down(self, number=1):
        self.pending.append(self.contacts_after(number))

    def up(self, number=1):
        self.pending.append(self.contacts_after(-number))

    def contacts_after(self, change):
        return lambda: setattr(self, "contacts", self.contacts + change)

    def drain(self):
        if self.broken:
            raise OSError(errno.ENODEV, "gone")
        events, self.pending = self.pending, []
        for event in events:
            event()
        return bool(events)

    def resync(self):
        if self.broken:
            raise OSError(errno.ENODEV, "gone")

    def grab(self):
        if self.grab_error:
            raise OSError(self.grab_error, "synthetic")
        self.grabbed = True
        self.history.append("grab")
        if self.on_grab:
            self.on_grab()

    def ungrab(self):
        self.grabbed = False
        self.history.append("ungrab")

    def close(self):
        self.closed = True
        self.grabbed = False
        os.close(self.read_fd)
        os.close(self.write_fd)


class ControllerCase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.light = FakeBacklight()
        self.touch = FakeTouch()
        self.available = self.touch
        self.controller = display.Controller(POLICY, self.light, lambda: self.available, self.clock)
        self.controller.tick()
        self.addCleanup(self.controller.shutdown)

    def at(self, seconds):
        self.clock.now = 1000.0 + seconds
        self.controller.tick()
        return self.controller.state

    def tap(self):
        self.touch.down()
        self.touch.up()
        self.controller.tick()

    def turn_off(self):
        self.assertEqual(self.at(DIM), display.DIMMED)
        self.assertEqual(self.at(OFF), display.OFF)


class TimerTests(ControllerCase):
    def test_exact_boundaries(self):
        self.assertEqual(self.at(DIM - 0.001), display.NORMAL)
        self.assertEqual(self.at(DIM), display.DIMMED)
        self.assertEqual(self.at(OFF - 0.001), display.DIMMED)
        self.assertEqual(self.at(OFF), display.OFF)
        self.assertEqual(self.light.level, "off")
        self.assertTrue(self.touch.grabbed)
        self.assertEqual(self.controller.report(), ("off", 0))

    def test_timeout_points_at_next_transition(self):
        self.assertEqual(self.controller.timeout(), DIM)
        self.at(DIM)
        self.assertEqual(self.controller.timeout(), OFF - DIM)

    def test_wall_clock_is_irrelevant(self):
        with mock.patch("time.time", return_value=4e9), mock.patch("time.time_ns", return_value=0):
            self.assertEqual(self.at(DIM - 1), display.NORMAL)
            self.assertEqual(self.at(DIM), display.DIMMED)

    def test_tap_while_dimmed_restores_without_grab(self):
        self.at(DIM)
        self.tap()
        self.assertEqual((self.controller.state, self.light.level), ("normal", "normal"))
        self.assertEqual(self.touch.history, [])
        self.assertEqual(self.at(2 * DIM - 1), display.NORMAL)

    def test_resting_finger_is_never_idle(self):
        self.touch.down()
        self.assertEqual(self.at(0), display.NORMAL)
        self.assertEqual(self.at(10 * OFF), display.NORMAL)
        self.touch.up()
        self.controller.tick()
        self.assertEqual(self.at(10 * OFF + DIM - 1), display.NORMAL)
        self.assertEqual(self.at(10 * OFF + DIM), display.DIMMED)

    def test_always_on(self):
        self.controller.apply_policy(replace(POLICY, always_on=True))
        self.assertEqual(self.at(100 * OFF), display.NORMAL)
        self.assertEqual(self.light.level, "normal")


class WakeTests(ControllerCase):
    def test_first_tap_is_consumed_until_every_contact_is_released(self):
        self.turn_off()
        self.touch.down()
        self.controller.tick()
        self.assertEqual((self.controller.state, self.light.level), ("waking", "normal"))
        self.touch.down()
        self.controller.tick()
        self.touch.up()
        self.controller.tick()
        self.assertEqual(self.controller.state, "waking")
        self.assertTrue(self.touch.grabbed)
        self.touch.up()
        self.controller.tick()
        self.assertEqual(self.controller.state, "normal")
        self.assertFalse(self.touch.grabbed)

    def test_quick_tap_wakes_and_resets_timer(self):
        self.turn_off()
        self.clock.now += 100
        self.tap()
        self.assertEqual(self.controller.state, "normal")
        self.assertFalse(self.touch.grabbed)
        self.assertEqual(self.at(OFF + 100 + DIM - 1), display.NORMAL)
        self.assertEqual(self.at(OFF + 100 + DIM), display.DIMMED)

    def test_contact_after_grab_aborts_shutoff(self):
        self.at(DIM)
        self.touch.on_grab = self.touch.down
        self.assertEqual(self.at(OFF), display.NORMAL)
        self.assertNotIn("off", self.light.calls)
        self.assertFalse(self.touch.grabbed)
        self.assertEqual(self.light.level, "normal")

    def test_contact_before_grab_prevents_grab(self):
        self.at(DIM)
        self.touch.down()
        self.assertEqual(self.at(OFF), display.NORMAL)
        self.assertEqual(self.touch.history, [])

    def test_busy_grab_stays_dimmed_and_retries(self):
        self.at(DIM)
        self.touch.grab_error = errno.EBUSY
        self.assertEqual(self.at(OFF), display.DIMMED)
        self.touch.grab_error = None
        self.assertEqual(self.at(OFF + 59), display.DIMMED)
        self.assertEqual(self.at(OFF + 60), display.OFF)


class PolicyTests(ControllerCase):
    changed = replace(POLICY, dim_after_minutes=10, off_after_minutes=20)

    def test_change_in_normal_restarts_timer(self):
        self.at(5 * 60)
        self.controller.apply_policy(self.changed)
        self.assertEqual(self.at(15 * 60 - 1), display.NORMAL)
        self.assertEqual(self.at(15 * 60), display.DIMMED)

    def test_change_in_dimmed_restores(self):
        self.at(DIM)
        self.controller.apply_policy(self.changed)
        self.assertEqual((self.controller.state, self.light.level), ("normal", "normal"))

    def test_change_in_off_restores_and_ungrabs(self):
        self.turn_off()
        self.controller.apply_policy(self.changed)
        self.assertEqual((self.controller.state, self.light.level), ("normal", "normal"))
        self.assertFalse(self.touch.grabbed)

    def test_change_in_off_with_contact_keeps_grab(self):
        self.turn_off()
        self.touch.down()
        self.controller.apply_policy(self.changed)
        self.assertEqual(self.controller.state, "waking")
        self.assertTrue(self.touch.grabbed)
        self.controller.apply_policy(POLICY)
        self.assertTrue(self.touch.grabbed)
        self.touch.up()
        self.controller.tick()
        self.assertEqual(self.controller.state, "normal")
        self.assertFalse(self.touch.grabbed)

    def test_change_in_fault_stays_fault(self):
        self.touch.broken = True
        self.available = None
        self.controller.tick()
        self.controller.apply_policy(self.changed)
        self.assertEqual((self.controller.state, self.light.level), ("fault", "normal"))

    def test_same_policy_is_not_a_change(self):
        self.at(DIM)
        self.controller.apply_policy(DisplayConfig())
        self.assertEqual(self.controller.state, "dimmed")


class FaultTests(ControllerCase):
    def test_device_loss_while_off_restores_first_and_rescans(self):
        self.turn_off()
        replacement = FakeTouch()
        self.touch.broken = True
        self.available = None
        original = self.touch.close
        level_at_close = []
        self.touch.close = lambda: (level_at_close.append(self.light.level), original())
        self.controller.tick()
        self.assertEqual(level_at_close, ["normal"])
        self.assertEqual(self.controller.state, "fault")
        self.assertEqual(self.controller.timeout(), 2.0)
        self.assertEqual(self.at(10 * OFF), display.FAULT)
        self.assertEqual(self.light.level, "normal")
        self.available = replacement
        self.assertEqual(self.at(10 * OFF + 2), display.NORMAL)

    def test_no_device_never_turns_off(self):
        light = FakeBacklight()
        controller = display.Controller(POLICY, light, lambda: None, self.clock)
        for _ in range(5):
            self.clock.now += OFF
            controller.tick()
        self.assertEqual((controller.state, light.level), ("fault", "normal"))
        self.assertNotIn("off", light.calls)
        self.assertNotIn("dim", light.calls)

    def test_failed_off_returns_to_dimmed_and_retries(self):
        self.at(DIM)
        self.light.failing = {"off"}
        self.assertEqual(self.at(OFF), display.DIMMED)
        self.assertEqual(self.light.level, "dim")
        self.assertFalse(self.touch.grabbed)
        self.light.failing = set()
        self.assertEqual(self.at(OFF + 59), display.DIMMED)
        self.assertEqual(self.at(OFF + 60), display.OFF)

    def test_failed_restore_holds_the_grab_and_retries(self):
        self.turn_off()
        self.light.failing = {"normal"}
        self.tap()
        self.assertEqual(self.controller.state, "waking")
        self.assertTrue(self.touch.grabbed)
        self.light.failing = set()
        self.controller.tick()
        self.assertEqual((self.controller.state, self.light.level), ("normal", "normal"))
        self.assertFalse(self.touch.grabbed)

    def test_shutdown_restores_and_releases(self):
        self.turn_off()
        self.controller.shutdown()
        self.assertEqual(self.light.level, "normal")
        self.assertTrue(self.touch.closed)


class LinkTests(ControllerCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "c.sock")
        self.link = display.Link(self.path, self.clock)
        self.addCleanup(self.link.close)

    def listen(self):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(self.path)
        listener.listen(1)
        return listener

    def turn(self):
        display.serve_once(self.controller, self.link, None, 0.05)

    def test_policy_state_and_backend_loss(self):
        listener = self.listen()
        self.turn()
        server, _ = listener.accept()
        self.addCleanup(server.close)
        server.settimeout(5)
        self.assertEqual(json.loads(server.recv(256))["state"], "normal")
        policy = asdict(replace(POLICY, dim_after_minutes=1, off_after_minutes=2))
        message = {"type": "policy", "revision": 1, "display": policy}
        server.sendall(b"not json\n" + json.dumps(message).encode() + b"\n")
        self.turn()
        self.assertEqual(self.controller.policy.dim_after_minutes, 1)
        server.close()
        listener.close()
        os.unlink(self.path)
        self.turn()
        self.turn()
        self.assertIsNone(self.link.sock)
        self.assertEqual(self.controller.policy.dim_after_minutes, 1)
        self.clock.now += 60
        self.turn()
        self.assertEqual(self.controller.state, "dimmed")
        self.clock.now += 60
        self.turn()
        self.assertEqual(self.controller.state, "off")
        self.tap()
        self.assertEqual(self.controller.state, "normal")

    def test_backoff_is_bounded(self):
        delays = []
        for _ in range(8):
            self.link.connect()
            delays.append(self.link.retry_in())
            self.clock.now += delays[-1]
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30, 30])

    def test_invalid_policy_is_refused(self):
        bad = asdict(POLICY) | {"off_after_minutes": 1}
        for value in (b"[]", b"{", json.dumps({"type": "policy", "display": bad}).encode()):
            with self.subTest(value=value):
                self.assertIsNone(display.parse_policy(value))


class RestoreCommandTests(unittest.TestCase):
    def test_restore_writes_normal_brightness_and_exits(self):
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)  # main() changes the umask.
        with tempfile.TemporaryDirectory() as folder:
            device = Path(folder) / "backlight" / "panel"
            device.mkdir(parents=True)
            for name, value in (("type", "raw"), ("max_brightness", "255"), ("brightness", "0")):
                (device / name).write_text(value + "\n")
            (device / "bl_power").write_text("4\n")
            config = Path(folder) / "dashboard.toml"
            config.write_text("[display]\nnormal_percent = 80\n")
            found = mock.patch.object(
                display.backlight_module, "discover", lambda name: device
            )
            with found:
                self.assertEqual(main(["display", "--config", str(config), "--restore"]), 0)
            self.assertEqual((device / "brightness").read_text().strip(), "204")
            self.assertEqual((device / "bl_power").read_text().strip(), "0")


if __name__ == "__main__":
    unittest.main()
