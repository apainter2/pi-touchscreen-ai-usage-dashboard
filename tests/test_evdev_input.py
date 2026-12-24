import os
import struct
import unittest
from unittest import mock

import test_support  # noqa: F401  (adds src to the path)
from ai_usage_dashboard import evdev_input as ev


def events(*items):
    return b"".join(ev.EVENT.pack(0, 0, *item) for item in items)


class FakeKernel:
    """Answers the contact state ioctls of a two-slot device."""

    def __init__(self):
        self.identifiers = [-1, -1]
        self.button = False
        self.calls = []

    def __call__(self, fd, request, argument=0):
        self.calls.append((request, argument if isinstance(argument, int) else None))
        number = request & 0xFF
        if number == 0x18:
            if self.button:
                argument[ev.BTN_TOUCH // 8] |= 1 << (ev.BTN_TOUCH % 8)
        elif number == 0x40 + ev.ABS_MT_SLOT:
            argument[:] = struct.pack("6i", 0, 0, 1, 0, 0, 0)
        elif number == 0x0A:
            argument[:] = struct.pack("I2i", ev.ABS_MT_TRACKING_ID, *self.identifiers)
        return 0


class TouchDeviceTests(unittest.TestCase):
    def setUp(self):
        read_fd, self.write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        self.addCleanup(os.close, self.write_fd)
        self.device = ev.TouchDevice(read_fd, multitouch=True)
        self.addCleanup(self.device.close)
        self.kernel = FakeKernel()
        patcher = mock.patch.object(ev.fcntl, "ioctl", self.kernel)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, *items):
        os.write(self.write_fd, events(*items))
        return self.device.drain()

    def test_ioctl_numbers_and_event_size(self):
        self.assertEqual(ev.EVIOCGRAB, 0x40044590)
        if struct.calcsize("l") == 8:
            self.assertEqual(ev.EVENT.size, 24)

    def test_multitouch_release_order(self):
        self.assertFalse(self.device.drain())
        down = lambda slot, ident: (
            (ev.EV_ABS, ev.ABS_MT_SLOT, slot),
            (ev.EV_ABS, ev.ABS_MT_TRACKING_ID, ident),
        )
        self.assertTrue(self.send(*down(0, 5), *down(1, 6), (ev.EV_SYN, ev.SYN_REPORT, 0)))
        self.assertEqual(self.device.contacts, 2)
        self.send(*down(0, -1))
        self.assertEqual(self.device.contacts, 1)
        self.send(*down(1, -1))
        self.assertEqual(self.device.contacts, 0)

    def test_dropped_events_resync_from_the_kernel(self):
        self.send((ev.EV_ABS, ev.ABS_MT_TRACKING_ID, 1))
        self.kernel.identifiers = [-1, 9]
        activity = self.send(
            (ev.EV_SYN, ev.SYN_DROPPED, 0),
            (ev.EV_ABS, ev.ABS_MT_TRACKING_ID, 3),
            (ev.EV_SYN, ev.SYN_REPORT, 0),
        )
        self.assertTrue(activity)
        self.assertEqual(self.device._active, {1})

    def test_single_touch_button(self):
        self.send((ev.EV_KEY, ev.BTN_TOUCH, 1))
        self.assertEqual(self.device.contacts, 1)
        self.send((ev.EV_KEY, ev.BTN_TOUCH, 0))
        self.assertEqual(self.device.contacts, 0)

    def test_grab_passes_the_value(self):
        self.device.grab()
        self.device.ungrab()
        self.assertEqual(self.kernel.calls, [(ev.EVIOCGRAB, 1), (ev.EVIOCGRAB, 0)])

    def test_closed_device_raises(self):
        read_fd, write_fd = os.pipe()
        os.close(write_fd)
        device = ev.TouchDevice(read_fd, multitouch=False)
        self.addCleanup(device.close)
        with self.assertRaises(OSError):
            device.drain()

    def test_no_matching_node(self):
        self.assertIsNone(ev.find_touchscreen("auto", "/nonexistent/event*"))


if __name__ == "__main__":
    unittest.main()
