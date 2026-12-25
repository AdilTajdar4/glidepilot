import ctypes
import struct
import sys
import unittest
from unittest import mock

from glidepilot.actions import Action, parse_action
from glidepilot.geometry import ScreenRegion
from glidepilot.platform import win32
from glidepilot.platform.base import PlatformError, WindowInfo
from glidepilot.platform.desktop import DesktopController, split_text
from glidepilot.platform.mock import MockDesktop
from glidepilot.platform.overlay import target_rectangle
from glidepilot.platform.pointer import PyAutoGuiInput
from glidepilot.platform.window import XdotoolWindows
from glidepilot.safety import PanicStopError, StopController
from tests.support import act


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.mock = MockDesktop()
        self.stop = StopController()
        self.controller = DesktopController(self.mock, self.stop.check, sleep=lambda s: None)

    def execute(self, kind, region=None, **fields):
        action = parse_action(act(kind, target="thing", **fields))
        self.controller.execute(action, region or self.mock.region)
        return self.mock.events

    def test_clicks_land_on_mapped_pixels(self):
        region = ScreenRegion(-1920, 100, 1920, 1080)
        cases = {"click": ("left", 1), "double_click": ("left", 2), "right_click": ("right", 1)}
        for kind, expected in cases.items():
            self.mock.events.clear()
            events = self.execute(kind, region, x=500, y=500)
            self.assertEqual(events, [("move", -960, 640), ("click", *expected)])

    def test_move_does_not_click(self):
        self.assertEqual(self.execute("move", x=0, y=0), [("move", 0, 0)])

    def test_drag(self):
        events = self.execute("drag", x=0, y=0, x2=1000, y2=1000)
        self.assertEqual(events[:2], [("move", 0, 0), ("button_down", "left")])
        self.assertEqual(events[-2:], [("drag", 639, 359), ("button_up", "left")])

    def test_scroll_direction(self):
        self.assertEqual(
            self.execute("scroll", direction="down", amount=2), [("scroll", 0, -1)] * 2
        )
        self.mock.events.clear()
        events = self.execute("scroll", direction="right", amount=1, x=500, y=500)
        self.assertEqual([e[0] for e in events], ["move", "scroll"])

    def test_hotkey_order(self):
        events = self.execute("hotkey", keys=["ctrl", "shift", "s"])
        downs = [e[1] for e in events if e[0] == "key_down"]
        ups = [e[1] for e in events if e[0] == "key_up"]
        self.assertEqual((downs, ups), (["ctrl", "shift", "s"], ["s", "shift", "ctrl"]))

    def test_typing_ignores_coordinates(self):
        self.mock.focused = True
        self.execute("type", text="hi", x=1, y=1)
        self.assertEqual(self.mock.text, "hi")
        self.assertNotIn("move", [e[0] for e in self.mock.events])

    def test_stop_lands_in_the_middle_of_typing(self):
        self.mock.focused = True
        original = self.mock.type_text

        def type_text(text):
            original(text)
            if len(self.mock.text) == 3:
                self.stop.stop()

        self.mock.type_text = type_text
        with self.assertRaises(PanicStopError):
            self.execute("type", text="abcdefgh")
        self.assertEqual(self.mock.text, "abc")

    def test_stop_during_drag_or_hotkey_releases_everything(self):
        for kind, trigger, fields in (
            ("drag", "drag_move", {"x": 0, "y": 0, "x2": 9, "y2": 9}),
            ("hotkey", "key_down", {"keys": ["ctrl", "s"]}),
        ):
            with self.subTest(kind):
                self.setUp()
                original = getattr(self.mock, trigger)

                def wrapped(*args, original=original):
                    original(*args)
                    self.stop.stop()

                setattr(self.mock, trigger, wrapped)
                with self.assertRaises(PanicStopError):
                    self.execute(kind, **fields)
                self.assertEqual(self.mock.held, set())

    def test_nothing_happens_after_stop(self):
        self.stop.stop()
        with self.assertRaises(PanicStopError):
            self.execute("click", x=1, y=1)
        self.assertEqual(self.mock.events, [])

    def test_split_text(self):
        self.assertEqual(split_text("ab\u00e9\u00e8c"), ["a", "b", "\u00e9\u00e8", "c"])


class FakeUser32:
    def __init__(self):
        self.sent = []
        self.positions = []
        self.swapped = 0
        self.blocked = False
        self.foreground = 77

    def SendInput(self, count, array, size):
        assert size == ctypes.sizeof(win32.Input)
        if self.blocked:
            return 0
        if isinstance(array, ctypes.Array):
            for event in array:
                if event.type == win32.INPUT_MOUSE:
                    self.sent.append(("mouse", event.mi.dwFlags, event.mi.mouseData))
                else:
                    self.sent.append(("key", event.ki.wVk, event.ki.wScan, event.ki.dwFlags))
        return count

    def SetCursorPos(self, x, y):
        self.positions.append((x, y))
        return 1

    def GetSystemMetrics(self, index):
        return self.swapped if index == win32.SM_SWAPBUTTON else 0

    def VkKeyScanW(self, char):
        return {"s": 0x53, "+": 0x1BB}.get(char, -1)

    def GetCursorPos(self, pointer):
        pointer._obj.x, pointer._obj.y = -5, 9
        return 1

    def GetAsyncKeyState(self, key):
        return -32768 if key == win32.VK_ESCAPE else 0

    def GetForegroundWindow(self):
        return self.foreground

    def GetWindowTextW(self, handle, buffer, size):
        buffer.value = "Untitled - Notepad"

    def GetWindowThreadProcessId(self, handle, pointer):
        pointer._obj.value = 4242

    def IsWindow(self, handle):
        return handle in (77, 88)

    def IsIconic(self, handle):
        return 0

    def SetForegroundWindow(self, handle):
        self.foreground = handle
        return 1


class FakeKernel32:
    closed = 0

    def OpenProcess(self, access, inherit, pid):
        return 5 if pid == 4242 else 0

    def QueryFullProcessImageNameW(self, process, flags, buffer, size):
        buffer.value = r"C:\Windows\System32\notepad.exe"
        return 1

    def CloseHandle(self, handle):
        self.closed += 1


class Win32Test(unittest.TestCase):
    """Checks the native Windows backend on any OS with a stand-in for user32.dll."""

    def setUp(self):
        self.user32 = FakeUser32()
        self.input = win32.Win32Input(self.user32)

    def test_structures_match_the_windows_abi(self):
        pointer = struct.calcsize("P")
        self.assertEqual(ctypes.sizeof(win32.Input), 40 if pointer == 8 else 28)
        self.assertEqual(win32.Input.mi.offset, 8 if pointer == 8 else 4)

    def test_mouse(self):
        self.input.move(-100, 20)
        self.input.click("left", 2)
        self.assertEqual(self.user32.positions, [(-100, 20)])
        self.assertEqual([e[1] for e in self.user32.sent], [2, 4, 2, 4])

    def test_left_handed_mouse(self):
        self.user32.swapped = 1
        self.input.click("left", 1)
        self.assertEqual([e[1] for e in self.user32.sent], [8, 16])

    def test_wheel_down_is_a_negative_dword(self):
        self.input.scroll(0, -1)
        self.assertEqual(self.user32.sent, [("mouse", 0x0800, 0xFFFFFF88)])

    def test_unicode_typing_uses_surrogate_pairs(self):
        self.input.type_text("\u00e9\U0001f600\n")
        keys = self.user32.sent
        self.assertEqual([k[2] for k in keys[:2]], [0xE9, 0xE9])
        self.assertEqual([k[2] for k in keys[2:6]], [0xD83D, 0xDE00, 0xD83D, 0xDE00])
        self.assertEqual([k[1] for k in keys[6:]], [0x0D, 0x0D])

    def test_keys(self):
        self.input.key_down("left")
        self.input.key_up("left")
        self.input.key_down("s")
        self.assertEqual(
            self.user32.sent, [("key", 0x25, 0, 1), ("key", 0x25, 0, 3), ("key", 0x53, 0, 0)]
        )
        with self.assertRaisesRegex(PlatformError, "layout"):
            self.input.key_down("\u4e2d")

    def test_blocked_input_is_reported(self):
        self.user32.blocked = True
        with self.assertRaisesRegex(PlatformError, "administrator"):
            self.input.click("left", 1)

    def test_probe(self):
        probe = win32.Win32Probe(self.user32)
        self.assertEqual(probe.cursor(), (-5, 9))
        self.assertTrue(probe.escape_down())
        self.user32.GetAsyncKeyState = lambda key: 1
        self.assertTrue(probe.escape_down())

    def test_windows(self):
        kernel32 = FakeKernel32()
        windows = win32.Win32Windows(self.user32, kernel32)
        info = windows.foreground()
        self.assertEqual(info, WindowInfo("Untitled - Notepad", "notepad.exe", "77"))
        self.assertEqual(kernel32.closed, 1)
        self.assertTrue(windows.activate(WindowInfo("x", "x", "88")))
        self.assertFalse(windows.activate(WindowInfo("gone", "x", "99")))


class PyAutoGuiTest(unittest.TestCase):
    """The PyAutoGUI backend with a stand-in for the library itself."""

    def backend(self, platform="linux", xdotool=None):
        self.gui = mock.Mock()
        self.clip = mock.Mock(PyperclipException=RuntimeError)
        self.clip.paste.return_value = "old"
        for patch in (
            mock.patch.dict(sys.modules, {"pyautogui": self.gui, "pyperclip": self.clip}),
            mock.patch("glidepilot.platform.pointer.sys.platform", platform),
            mock.patch("glidepilot.platform.pointer.shutil.which", return_value=xdotool),
            mock.patch("glidepilot.platform.pointer.time.sleep"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        return PyAutoGuiInput()

    def test_plain_text_is_typed(self):
        self.backend().type_text("a")
        self.gui.write.assert_called_once_with("a")

    def test_less_than_sign_is_not_left_to_pyautogui_on_x11(self):
        self.backend().type_text("<")
        self.gui.write.assert_not_called()
        self.clip.copy.assert_any_call("<")

    def test_xdotool_is_preferred_and_its_failure_is_reported(self):
        backend = self.backend(xdotool="/usr/bin/xdotool")
        with mock.patch("glidepilot.platform.pointer.subprocess.run") as run:
            run.return_value.returncode = 0
            backend.type_text("-")
            self.assertEqual(run.call_args[0][0][-2:], ["--", "-"])
            run.return_value.returncode = 1
            with self.assertRaises(PlatformError):
                backend.type_text("a")

    def test_other_scripts_are_pasted_and_the_clipboard_restored(self):
        for platform, modifier in (("linux", "ctrl"), ("darwin", "command")):
            with self.subTest(platform):
                self.backend(platform).type_text("\u4f60\u597d")
                self.assertEqual(self.gui.keyDown.call_args_list[0], mock.call(modifier))
                copied = [c[0][0] for c in self.clip.copy.call_args_list]
                self.assertEqual(copied, ["\u4f60\u597d", "old"])

    def test_missing_clipboard_tool_is_an_error_not_silence(self):
        backend = self.backend()
        self.clip.paste.side_effect = RuntimeError("no xclip")
        with self.assertRaisesRegex(PlatformError, "xclip"):
            backend.type_text("\u00e9")

    def test_library_that_exits_on_import_is_handled(self):
        def importer(name, *args, **kwargs):
            if name == "pyautogui":
                raise SystemExit("install tkinter")
            return original(name, *args, **kwargs)

        original = __import__
        with (
            mock.patch("builtins.__import__", importer),
            self.assertRaisesRegex(PlatformError, "python3-tk"),
        ):
            PyAutoGuiInput()


class SmallPiecesTest(unittest.TestCase):
    def test_overlay_rectangle(self):
        region = ScreenRegion(100, 0, 1001, 1001)
        self.assertEqual(
            target_rectangle(region, Action("click", x=500, y=500)), (568, 468, 632, 532)
        )
        boxed = Action("click", x=1, y=1, box=(100, 200, 300, 400))
        self.assertEqual(target_rectangle(region, boxed), (194, 194, 406, 406))
        self.assertIsNone(target_rectangle(region, Action("wait")))

    def test_xdotool_window_with_and_without_the_tool(self):
        with mock.patch("glidepilot.platform.window.shutil.which", return_value=None):
            self.assertIsNone(XdotoolWindows().foreground())
        replies = {
            ("xdotool", "getactivewindow"): "42",
            ("xdotool", "getwindowname", "42"): "me@box: ~",
            ("xprop", "-id", "42", "WM_CLASS"): 'WM_CLASS(STRING) = "xterm", "XTerm"',
        }
        with (
            mock.patch("glidepilot.platform.window.shutil.which", return_value="/x"),
            mock.patch("glidepilot.platform.window._run", lambda c: replies.get(tuple(c))),
        ):
            self.assertEqual(
                XdotoolWindows().foreground(), WindowInfo("me@box: ~", "XTerm", "42")
            )


class DpiTest(unittest.TestCase):
    @mock.patch.object(ctypes, "WinDLL", create=True)
    def test_fallback_outcomes(self, load):
        api = load.return_value
        api.SetProcessDpiAwarenessContext.return_value = 0
        api.SetProcessDpiAwareness.return_value = -2147024891
        self.assertEqual(win32.enable_dpi_awareness(), "already-configured")
        api.SetProcessDPIAware.assert_not_called()
        api.SetProcessDpiAwareness.return_value = -1
        api.SetProcessDPIAware.return_value = 0
        self.assertEqual(win32.enable_dpi_awareness(), "unknown")
        api.SetProcessDPIAware.return_value = 1
        self.assertEqual(win32.enable_dpi_awareness(), "system")
