import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from glidepilot import cli, config
from glidepilot import corner_app as app


class CornerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"GLIDEPILOT_HOME": directory.name})
        env.start()
        self.addCleanup(env.stop)
        for k in ("GLIDEPILOT_PROVIDER", "GEMINI_API_KEY", "OPENAI_API_KEY"):
            os.environ.pop(k, None)
        self.c = app.Controller()

    def test_preferences(self):
        self.assertEqual(app.preferences().provider, "gemini")
        config.save({"max_steps": 9, "base_url": "https://old.invalid"})
        app.save_provider("gemini", "flash", " secret ")
        if sys.platform == "win32":
            self.assertNotIn("secret", config.config_path().read_text())
        app.save_provider("openai", "custom", "other")
        app.save_provider("gemini", "flash", "")
        current = config.load()
        self.assertEqual(current.api_keys, {"gemini": "secret", "openai": "other"})
        self.assertEqual((current.max_steps, current.model, current.base_url), (9, "flash", ""))
        app.save_provider("ollama", "", "")
        self.assertEqual(app.preferences().provider, "ollama")

    def test_missing_key(self):
        with self.assertRaises(config.ConfigError):
            app.save_provider("gemini", "", "")
        self.assertFalse(config.config_path().exists())

    def test_parse(self):
        self.assertEqual(app.parse_voice("  Open   Chrome. "), "Open Chrome.")
        self.assertEqual(app.parse_voice("STOP!"), "")
        self.assertEqual(app.parse_voice("stop the timer"), "stop the timer")

    def test_speech(self):
        process = Mock()
        self.c.speech.process = process
        process.stdout.readline.side_effect = ["ready\n", "text:open maps\n"]
        with patch.object(self.c.speech, "listen"), patch.object(self.c, "submit") as send:
            self.c.mic()
            self.c.speech._capture(process)
            self.c.poll()
            send.assert_called_once_with("open maps")
            self.assertFalse(self.c.busy)
            self.c.mic()
            self.c.stop()
            self.c.speech.events.put((process, "text:late command"))
            self.c.poll()
            self.assertEqual(send.call_count, 1)

    @patch.object(app, "open_desktop")
    @patch.object(app, "RunManager")
    def test_run(self, manager, desktop):
        app.save_provider("ollama", "", "")
        self.assertEqual(self.c.mode, "guide")
        self.c.toggle()
        self.c.submit("open maps")
        self.c.submit("duplicate")
        self.c.toggle()
        run = manager.return_value
        run.start.assert_called_once_with("open maps", "act")
        self.assertEqual(self.c.mode, "act")
        for kind, value in [
            ("approval", False),
            ("approval", True),
            ("guide", True),
            ("question", "Paris"),
        ]:
            p = dict(id="current", kind=kind)
            run.snapshot.return_value = dict(pending=p, running=True, phase="acting")
            self.c.poll()
            self.c.answer(dict(p, id="expired"), True)
            self.c.answer(p, value)
            run.resolve.assert_called_once_with("current", kind, value)
            run.resolve.reset_mock()
        self.c.stop()
        run.stop.assert_called_once()
        run.snapshot.return_value = dict(
            pending=None,
            running=False,
            phase="idle",
            result=dict(status="stopped", message="By owner"),
        )
        self.c.poll()
        self.assertFalse(self.c.busy)
        self.assertIn("Stopped", self.c.status)

    def test_widget_without_display(self):
        with patch.dict(sys.modules, {"tkinter": Mock()}), patch.object(app, "Windows"):
            root = Mock()
            root.winfo_screenwidth.return_value = 1024
            root.winfo_screenheight.return_value = 768
            root.winfo_reqwidth.return_value = 400
            root.winfo_reqheight.return_value = 120
            root.winfo_fpixels.return_value = 96.0
            with patch.object(app.sys, "platform", "linux"):
                widget = app.Widget(root)
            widget.collapse()
            self.assertTrue(widget.collapsed)
            widget.collapse()
            widget.entry.get.return_value = "open maps"
            with patch.object(widget.c, "submit") as send:
                widget.send()
                send.assert_called_once_with("open maps")
            root.after.reset_mock()
            with (
                patch.object(widget.c, "poll", side_effect=KeyError("unexpected")),
                self.assertRaises(KeyError),
            ):
                widget.tick()
            root.after.assert_called_once_with(50, widget.tick)
            widget.close()
            root.destroy.assert_called_once()

    @patch.object(app, "main", return_value=0)
    def test_cli(self, main):
        self.assertEqual(cli.main(["widget"]), 0)
        main.assert_called_once()

    def test_windows_focus_only_for_explicit_edits(self):
        api = Mock()
        api.GetAncestor.return_value = 101
        api.GetForegroundWindow.return_value = 202
        api.GetWindowLongW.return_value = 0
        root = Mock()
        root.winfo_id.return_value = 100
        with patch.object(app.ctypes, "windll", create=True) as dll:
            dll.user32 = api
            win = app.Windows(root)
            self.assertTrue(api.SetWindowLongW.call_args.args[-1] & 0x08000000)
            api.SetForegroundWindow.assert_not_called()
            event = Mock()
            event.widget = {"state": "disabled"}
            win.edit(event)
            api.SetForegroundWindow.assert_not_called()
            from unittest.mock import MagicMock

            event.widget = MagicMock()
            win.edit(event)
            self.assertEqual(api.SetForegroundWindow.call_args.args[0].value, 101)
            api.GetForegroundWindow.return_value = 101
            win.release()
            self.assertEqual(api.SetForegroundWindow.call_args.args[0].value, 202)

    def test_cancel_words(self):
        for text in ("Stop.", "ruk jao", "رک جاؤ\u06d4", "रद्द करें।", "إلغاء", "توقف"):
            self.assertEqual(app.parse_voice(text), "", text)

    def test_unknown_saved_language_falls_back(self):
        config.save({"language": "ur"})
        self.assertEqual(app.Controller().language, "auto")
        config.save({"language": "ur-PK"})
        self.assertEqual(app.Controller().language, "ur-PK")

    def test_voice_error_shows_what_was_heard(self):
        self.c.listening = True
        self.c.speech.events.put((None, "text:book a flight"))
        with self.assertRaisesRegex(RuntimeError, "Settings.*Heard: book a flight"):
            self.c.poll()
        self.assertFalse(self.c.busy)

    def test_hotkey_catches_short_taps(self):
        win = app.Windows.__new__(app.Windows)
        win.user = Mock()
        states = {17: -32768, 18: -32768, 77: 1}
        win.user.GetAsyncKeyState.side_effect = states.get
        self.assertTrue(win.hotkey())
        states[17] = 1  # released, although it was pressed earlier
        self.assertFalse(win.hotkey())

    def test_single_instance(self):
        with (
            patch.object(app.ctypes, "WinDLL", create=True),
            patch.object(app.ctypes, "get_last_error", create=True) as error,
        ):
            error.return_value = 0
            self.assertTrue(app.first_instance())
            error.return_value = 183
            self.assertFalse(app.first_instance())
