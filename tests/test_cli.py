import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

from glidepilot import cli, config
from glidepilot.doctor import run_checks
from glidepilot.platform.base import PlatformError
from glidepilot.platform.mock import MockDesktop
from glidepilot.voice import VoiceError, transcribe
from tests.support import IsolatedTest, ScriptedProvider, act, center


class CliTest(IsolatedTest):
    def cli(self, *args):
        self.out, self.err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            return cli.main(list(args))

    def run_task(self, replies, *args):
        self.mock = MockDesktop()
        self.provider = ScriptedProvider(replies)
        config.save({"start_delay": 0.0, "settle_delay": 0.0, "overlay": False})
        with (
            mock.patch.object(cli, "open_desktop", lambda *a: self.mock.desktop()),
            mock.patch.object(cli, "create_provider", lambda c: self.provider),
            mock.patch.object(cli.signal, "signal"),
            mock.patch.object(sys, "stdin", io.StringIO("yes\n" * 5)),
        ):
            return self.cli("run", *args)

    def test_run(self):
        save = act("click", target="Save button", **center(MockDesktop.SAVE, MockDesktop()))
        code = self.run_task([save, act("done", text="Saved it")], "save", "my", "note")
        self.assertEqual(code, 0)
        self.assertEqual(self.mock.saved, "")
        self.assertIn("save my note", self.provider.exchanges[0].prompt)
        self.assertIn("Click Save button", self.out.getvalue())
        self.assertIn("Done: Saved it", self.out.getvalue())

    def test_piped_input_cannot_approve(self):
        send = act("click", target="Send button", **center(MockDesktop.SEND, MockDesktop()))
        code = self.run_task([send, send], "send")
        self.assertIsNone(self.mock.sent)
        self.assertEqual(code, 3)
        self.assertIn("no terminal", self.out.getvalue())

    def test_run_without_a_task(self):
        self.assertEqual(self.run_task([]), 2)

    def test_errors_are_one_line(self):
        self.assertEqual(self.cli("run", "x", "--provider", "lmstudio"), 1)
        self.assertEqual(self.err.getvalue(), "glidepilot: provider lmstudio needs --model\n")

    def test_providers(self):
        self.assertEqual(self.cli("providers"), 0)
        self.assertIn("* ollama", self.out.getvalue())
        self.assertIn("needs GEMINI_API_KEY", self.out.getvalue())
        with mock.patch.object(sys, "stdin", io.StringIO()):
            self.assertEqual(self.cli("providers", "--use", "gemini", "--model", "g"), 0)
        self.assertIn("* gemini      g ", self.cli("providers") or self.out.getvalue())

    def test_key_is_prompted_for_and_stored_privately(self):
        terminal = mock.Mock(isatty=lambda: True)
        with (
            mock.patch.object(sys, "stdin", terminal),
            mock.patch.object(cli.getpass, "getpass", return_value=" secret "),
        ):
            self.cli("providers", "--use", "groq")
        self.assertEqual(config.load().api_keys, {"groq": "secret"})
        self.assertNotIn("secret", self.out.getvalue())
        if os.name == "posix":
            self.assertEqual(config.config_path().stat().st_mode & 0o777, 0o600)


class ConfigTest(IsolatedTest):
    def test_precedence(self):
        config.save({"max_steps": 10, "model": "file", "timeout": 60})
        with mock.patch.dict(
            os.environ, {"GLIDEPILOT_MODEL": "env", "GLIDEPILOT_OVERLAY": "false"}
        ):
            loaded = config.load({"max_steps": 12, "model": None})
        self.assertEqual((loaded.max_steps, loaded.model, loaded.timeout), (12, "env", 60.0))
        self.assertIs(loaded.overlay, False)

    def test_changing_the_provider_drops_the_other_ones_model(self):
        config.save({"provider": "gemini", "model": "gemini-x"})
        self.assertEqual(config.load().model, "gemini-x")
        self.assertEqual(config.load({"provider": "ollama"}).model, "")
        self.assertEqual(config.load({"provider": "ollama", "model": "m"}).model, "m")

    def test_bad_files_and_values(self):
        for content in ("{", "[]", '{"max_stepz": 5}', '{"max_steps": "many"}', '{"max_steps": 0}',
                        '{"overlay": 3}', '{"max_steps": true}'):  # fmt: skip
            with self.subTest(content):
                config.config_path().write_text(content, "utf-8")
                with self.assertRaises(config.ConfigError):
                    config.load()

    def test_byte_order_mark(self):
        config.config_path().write_bytes(
            b"\xef\xbb\xbf" + json.dumps({"max_steps": 7}).encode()
        )
        self.assertEqual(config.load().max_steps, 7)


class DoctorTest(IsolatedTest):
    def levels(self, opener):
        settings = config.Config(provider="gemini")  # fails offline: there is no key
        return {c.name: c.level for c in run_checks(settings, opener)}

    def test_working_desktop(self):
        levels = self.levels(lambda *a: MockDesktop().desktop())
        for name in ("Screen", "Input", "Emergency stop", "Focused window"):
            self.assertEqual(levels[name], "ok", name)
        self.assertEqual(levels["Model"], "fail")

    def test_blank_screen_and_unknown_window(self):
        desktop = MockDesktop()
        desktop.TEXT = desktop.SAVE = desktop.SEND = (0, 0, 0, 0)
        desktop.window = None
        levels = self.levels(lambda *a: desktop.desktop())
        self.assertEqual((levels["Screen"], levels["Focused window"]), ("fail", "warn"))

    def test_no_desktop(self):
        def fail(*args):
            raise PlatformError("no display")

        self.assertEqual(self.levels(fail)["Desktop"], "fail")


class VoiceTest(unittest.TestCase):
    def test_missing_extra_is_explained(self):
        with (
            mock.patch.dict(sys.modules, {"faster_whisper": None}),
            self.assertRaisesRegex(VoiceError, r"glidepilot\[voice\]"),
        ):
            transcribe(None)

    def test_transcription(self):
        module = mock.Mock()
        module.WhisperModel.return_value.transcribe.return_value = (
            [mock.Mock(text=" open "), mock.Mock(text="notepad")], None,
        )  # fmt: skip
        with mock.patch.dict(sys.modules, {"faster_whisper": module}):
            self.assertEqual(transcribe(None), "open notepad")
