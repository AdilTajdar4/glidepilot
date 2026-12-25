import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from glidepilot import cli, config, fast_router
from glidepilot import corner_app as app
from glidepilot.hybrid_operator import HybridOperator
from glidepilot.platform.base import PlatformError


def make_widget():
    """The real widget on a stand-in for Tk."""
    root = Mock()
    root.winfo_screenwidth.return_value = 1024
    root.winfo_screenheight.return_value = 768
    root.winfo_reqwidth.return_value = 400
    root.winfo_reqheight.return_value = 120
    root.winfo_fpixels.return_value = 96.0
    with patch.object(app.sys, "platform", "linux"):
        widget = app.Widget(root)
    widget.panel.winfo_children.return_value = []
    widget.tk.StringVar.return_value.get.return_value = "Gemini · Free tier"
    widget.entry.get.return_value = ""
    return widget, root


class CornerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"GLIDEPILOT_HOME": directory.name, "GLIDEPILOT_TTS": "0"})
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
        self.assertEqual(self.c.mode, "act")
        self.c.submit("open maps")
        self.c.submit("duplicate")
        self.c.toggle()
        run = manager.return_value
        run.start.assert_called_once_with("open maps", "act")
        operator = manager.call_args.args[3]
        self.assertIs(operator.func, HybridOperator)
        self.assertIs(operator.keywords["memory"], self.c.memory)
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
            widget, root = make_widget()
            self.assertTrue(widget.collapsed)
            widget.expand()
            self.assertFalse(widget.collapsed)
            widget.collapse()
            self.assertTrue(widget.collapsed)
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

    def test_region_ownership(self):
        win = app.Windows.__new__(app.Windows)
        win.user, win.hwnd = Mock(), 1
        with patch.object(app.ctypes, "windll", create=True) as dll:
            gdi = dll.gdi32
            gdi.CreateRoundRectRgn.side_effect = [10, 11, 12, 13, 0]
            boxes = [(0, 60, 400, 108, 48), (0, 0, 400, 52, 24)]
            win.shape(boxes)
            win.user.SetWindowRgn.return_value = 0
            win.shape(boxes[:1])
            win.shape(boxes)
            self.assertEqual(win.user.SetWindowRgn.call_count, 2)
            self.assertEqual(
                [c.args[0].value for c in gdi.DeleteObject.call_args_list], [11, 12, 13]
            )

    def test_expansion_and_drag(self):
        with (
            patch.dict(sys.modules, {"tkinter": Mock()}),
            patch.object(app.time, "monotonic") as clock,
        ):
            clock.return_value = 10
            widget, root = make_widget()
            widget.expand()
            clock.return_value += 0.06
            widget.animate()
            width = widget.pill.configure.call_args.kwargs["width"]
            self.assertTrue(app.ORB_SIZE < width < app.PILL_WIDTH)
            clock.return_value += 0.2
            widget.animate()
            widget.pill.configure.assert_called_with(width=app.PILL_WIDTH)
            root.winfo_width.return_value = 400
            root.winfo_height.return_value = 48
            handle, click = Mock(), Mock()
            widget.drag(handle, click)
            start, move, end = [call.args[1] for call in handle.bind.call_args_list]
            start(Mock(x_root=100, y_root=100))
            move(Mock(x_root=-900, y_root=-900))
            self.assertEqual((widget.right, widget.bottom), (400, 48))
            end(Mock(x_root=-900, y_root=-900))
            click.assert_not_called()

    def test_failed_open_is_not_remembered_as_success(self):
        with (
            patch.object(app.sys, "platform", "win32"),
            patch.object(fast_router, "execute", side_effect=PlatformError("missing")),
        ):
            self.c.submit("chrome kholo")
            self.c.local.put(self.c.local.get(timeout=2))
            self.c.poll()
        self.assertFalse(self.c.memory.apps)
        self.assertIn("failed", self.c.memory.last_outcome)

    def test_tts_environment_alias(self):
        os.environ["GLIDEPILOT_TTS"] = "off"
        self.assertFalse(config.load().tts)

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

    def test_compact_geometry(self):
        self.assertTrue(44 <= app.ORB_SIZE <= 52)
        self.assertTrue(44 <= app.PILL_HEIGHT <= 54)
        self.assertTrue(360 <= app.PILL_WIDTH <= 420)

    @patch.object(app, "open_desktop")
    @patch.object(app, "RunManager")
    def test_guide_uses_the_plain_agent(self, manager, desktop):
        app.save_provider("ollama", "", "")
        self.c.toggle()
        self.c.submit("show me the settings")
        manager.return_value.start.assert_called_once_with("show me the settings", "guide")
        self.assertIs(manager.call_args.args[3], app.Agent)

    @patch.object(app, "open_desktop")
    @patch.object(app, "RunManager")
    def test_text_only_provider_acts_through_the_operator(self, manager, desktop):
        app.save_provider("deepseek", "", "key")
        self.c.submit("make a list of my files")
        manager.return_value.start.assert_called_once_with("make a list of my files", "act")
        self.assertFalse(manager.call_args.args[1].vision)

    def test_local_commands_are_remembered(self):
        with (
            patch.object(app.sys, "platform", "win32"),
            patch.object(fast_router, "execute", return_value="ok"),
            patch.object(app, "RunManager") as manager,
        ):
            for text in ("chrome kholo", 'type "my secret"'):
                self.c.submit(text)
                if self.c.launch:
                    self.c.local.put(self.c.local.get(timeout=2))
                    self.c.poll()
        manager.assert_not_called()
        memory = self.c.memory.render()
        self.assertIn("chrome kholo", memory)
        self.assertIn("Apps opened:\n- Chrome", memory)
        self.assertNotIn("my secret", memory)

    def test_windows_only_commands_go_to_the_operator_elsewhere(self):
        app.save_provider("ollama", "", "")
        with (
            patch.object(app.sys, "platform", "linux"),
            patch.object(app, "open_desktop"),
            patch.object(app, "RunManager") as manager,
            patch.object(fast_router, "execute", side_effect=PlatformError("needs Windows")),
        ):
            for text in ("open notepad", "volume up"):
                app.Controller().submit(text)
                manager.return_value.start.assert_called_with(text, "act")
        with (
            patch.object(app.sys, "platform", "win32"),
            patch.object(fast_router, "execute", side_effect=PlatformError("Click a window")),
            self.assertRaisesRegex(PlatformError, "Click a window"),
        ):
            app.Controller().submit("close window")

    def test_long_results_open_a_card_that_blocks_nothing(self):
        for message, card in (("Saved", False), ("word " * 40, True)):
            self.c.run = Mock()
            self.c.run.snapshot.return_value = dict(
                pending=None,
                running=False,
                phase="idle",
                result=dict(status="done", message=message),
            )
            self.c.poll()
            self.assertEqual(bool(self.c.pending), card)
            self.assertFalse(self.c.busy)

    def test_status_shows_the_spoken_line(self):
        self.c.run = Mock()
        steps = [dict(description="Run command: x", reason="Folder bana raha hoon")]
        self.c.run.snapshot.return_value = dict(
            pending=None, running=True, phase="acting", steps=steps
        )
        self.c.poll()
        self.assertEqual(self.c.status, "Folder bana raha hoon")

    def test_voice_feedback_setting(self):
        self.c.set_tts(False)
        self.assertIs(config.load().tts, False)
        del os.environ["GLIDEPILOT_TTS"]
        self.assertFalse(app.Controller().speaker.enabled)
        app.Controller().set_tts(True)
        self.assertTrue(app.Controller().speaker.enabled)

    def test_orb_and_pill_states(self):
        clock = Mock(return_value=100.0)
        with (
            patch.dict(sys.modules, {"tkinter": Mock()}),
            patch.object(app.time, "monotonic", clock),
        ):
            widget, _ = make_widget()
            self.assertEqual(widget.c.mode, "act")
            self.assertTrue(widget.collapsed)
            # Resting on the orb opens the pill; just passing over it does not.
            widget.rest(True)
            widget.refresh()
            self.assertTrue(widget.collapsed)
            clock.return_value += app.HOVER_SECONDS + 0.01
            widget.refresh()
            self.assertFalse(widget.collapsed)
            # Left alone, it closes again.
            clock.return_value += app.IDLE_SECONDS
            widget.refresh()
            self.assertTrue(widget.collapsed)
            # Not while the owner is writing.
            widget.expand()
            widget.edit()
            clock.return_value += app.IDLE_SECONDS
            widget.refresh()
            self.assertFalse(widget.collapsed)
            widget.escape()
            self.assertTrue(widget.collapsed)
            # Work keeps the pill open, with Stop in place of the mode.
            widget.c.launch = object()
            widget.stop, widget.mode = Mock(), Mock()
            widget.refresh()
            widget.collapse()
            self.assertFalse(widget.collapsed)
            widget.stop.pack.assert_called_once()
            widget.mode.pack_forget.assert_called_once()
            widget.c.launch = None
            widget.refresh()
            widget.mode.pack.assert_called_once()
            widget.options()
            self.assertTrue(widget.settings and widget.popover)
            widget.escape()
            self.assertFalse(widget.settings or widget.popover or widget.collapsed)

    def test_microphone_opens_the_pill_and_toggles(self):
        with patch.dict(sys.modules, {"tkinter": Mock()}):
            widget, _ = make_widget()
            with patch.object(widget.c.speech, "listen"):
                widget.mic()
                self.assertTrue(widget.c.listening)
                self.assertFalse(widget.collapsed)
                widget.mic()
                self.assertFalse(widget.c.listening)

    def test_question_is_answered_in_the_pill(self):
        with patch.dict(sys.modules, {"tkinter": Mock()}):
            widget, _ = make_widget()
            question = dict(id="1", kind="question", question="Which file?")
            widget.c.run = Mock()
            widget.c.run.snapshot.return_value = dict(
                pending=question, running=True, phase="acting", steps=[]
            )
            widget.refresh()
            self.assertTrue(widget.editing)
            self.assertFalse(widget.collapsed)
            widget.entry.get.return_value = "a.csv"
            widget.send()
            widget.c.run.resolve.assert_called_once_with("1", "question", "a.csv")
            self.assertFalse(widget.editing or widget.popover)

    def test_failed_start_keeps_the_text(self):
        with patch.dict(sys.modules, {"tkinter": Mock()}):
            widget, _ = make_widget()
            widget.entry.get.return_value = "book a flight"
            widget.safe(widget.send)
            widget.entry.insert.assert_called_with(0, "book a flight")
            self.assertIn("Settings", widget.c.status)
