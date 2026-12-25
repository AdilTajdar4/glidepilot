import os
import threading
import time
import unittest
from unittest import mock

from glidepilot import tts
from tests.support import IsolatedTest


class FakeSpeech:
    """Stands in for a speech process that talks until it is told to finish."""

    def __init__(self, text, seconds):
        self.text = text
        self.ends = time.monotonic() + seconds
        self.killed = False

    def poll(self):
        return 0 if self.killed or time.monotonic() >= self.ends else None

    def kill(self):
        self.killed = True

    def wait(self):
        return 0


class SpeakerTest(IsolatedTest):
    def speaker(self, seconds=0.0, **options):
        self.spoken = []
        self.started = threading.Event()

        def backend(text):
            speech = FakeSpeech(text, seconds)
            self.spoken.append(speech)
            self.started.set()
            return speech

        speaker = tts.Speaker(backend=backend, **options)
        self.addCleanup(speaker.close)
        return speaker

    def test_speaks_in_the_background(self):
        speaker = self.speaker(seconds=0.3)
        started = time.monotonic()
        self.assertTrue(speaker.speak("  Chrome \n khol raha hoon "))
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertTrue(speaker.wait(5))
        self.assertEqual([s.text for s in self.spoken], ["Chrome khol raha hoon"])
        self.assertFalse(self.spoken[0].killed)

    def test_new_text_replaces_old_speech(self):
        speaker = self.speaker(seconds=60)
        speaker.speak("first")
        self.assertTrue(self.started.wait(5))
        for number in range(50):
            speaker.speak(f"stale {number}")
        speaker.speak("latest")
        self.wait_until(lambda: self.spoken[-1].text == "latest")
        self.assertTrue(all(s.killed for s in self.spoken[:-1]))
        self.assertLess(len(self.spoken), 20)
        speaker.stop()
        self.assertTrue(speaker.wait(5))
        self.assertTrue(self.spoken[-1].killed)

    def test_mute(self):
        speaker = self.speaker(seconds=60)
        speaker.speak("long story")
        self.assertTrue(self.started.wait(5))
        speaker.enabled = False
        self.assertTrue(speaker.wait(5))
        self.assertFalse(speaker.speak("more"))
        speaker.enabled = True
        self.assertTrue(speaker.speak("again"))

    def test_environment_switch(self):
        for value in ("0", "false", "off"):
            with mock.patch.dict(os.environ, {"GLIDEPILOT_TTS": value}):
                self.assertFalse(tts.tts_enabled())
                self.assertFalse(self.speaker().speak("hello"))
        with mock.patch.dict(os.environ, {"GLIDEPILOT_TTS": "1"}):
            self.assertTrue(self.speaker(enabled=False).enabled)
        self.assertFalse(self.speaker(enabled=False).enabled)

    def test_headless_is_silent(self):
        with mock.patch.object(tts.sys, "platform", "linux"):
            self.assertIsNone(tts.find_backend())
            speaker = tts.Speaker()
        self.assertFalse(speaker.available)
        self.assertFalse(speaker.speak("hello"))
        self.assertIsNone(speaker._thread)
        self.assertTrue(speaker.wait(1))
        speaker.stop()
        speaker.close()

    def test_broken_engine_never_raises(self):
        speaker = tts.Speaker(backend=mock.Mock(side_effect=OSError("no audio device")))
        self.addCleanup(speaker.close)
        self.assertTrue(speaker.speak("hello"))
        self.assertTrue(speaker.wait(5))
        self.assertFalse(speaker.speak("hello"))

    def test_odd_input(self):
        speaker = self.speaker()
        for text in ("", "  ", None):
            self.assertFalse(speaker.speak(text))
        speaker.speak("word " * 1000)
        speaker.wait(5)
        self.assertLessEqual(len(self.spoken[0].text), tts.MAX_SPOKEN + 1)
        speaker.close()
        self.assertFalse(speaker.speak("after close"))


class BackendTest(unittest.TestCase):
    def test_script_language(self):
        for text, language in (
            ("Chrome khol raha hoon", ""),
            ("کروم کھول رہا ہوں", "ur"),
            ("مرحبا", "ar"),
            ("नमस्ते", "hi"),
        ):
            self.assertEqual(tts.script_language(text), language, text)

    def test_windows_text_never_reaches_the_command_line(self):
        with (
            mock.patch.object(tts.sys, "platform", "win32"),
            mock.patch.object(tts.os.path, "exists", return_value=True),
            mock.patch.object(tts, "_start") as start,
        ):
            tts.find_backend()("hi'; Remove-Item x")
        arguments, data = start.call_args.args
        self.assertIn("SpeechSynthesizer", arguments[-1])
        self.assertNotIn("Remove-Item", " ".join(arguments) + data)

    def test_windows_hidden_unicode_stdin(self):
        import base64

        text = "یہ ہے 'hello' $() & !"
        with (
            mock.patch.object(tts.sys, "platform", "win32"),
            mock.patch.object(tts.os.path, "exists", return_value=True),
            mock.patch.object(tts.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            mock.patch.object(tts.subprocess, "Popen") as start,
        ):
            tts.find_backend()(text)
        self.assertEqual(start.call_args.kwargs["creationflags"], 0x08000000)
        self.assertIn("OutputEncoding", start.call_args.args[0][-1])
        data = start.return_value.stdin.__enter__.return_value.write.call_args.args[0]
        language, payload = data.splitlines()
        self.assertEqual(language, "ur")
        self.assertEqual(base64.b64decode(payload).decode(), text)

    def test_windows_falls_back_to_pyttsx3(self):
        with (
            mock.patch.object(tts.sys, "platform", "win32"),
            mock.patch.object(tts.os.path, "exists", return_value=False),
            mock.patch.object(tts.importlib.util, "find_spec") as find,
            mock.patch.object(tts, "_start") as start,
        ):
            tts.find_backend()("hello")
            self.assertIn("pyttsx3", start.call_args.args[0][-1])
            find.return_value = None
            self.assertIsNone(tts.find_backend())

    def test_mac_reads_from_stdin(self):
        with (
            mock.patch.object(tts.sys, "platform", "darwin"),
            mock.patch.object(tts.shutil, "which", return_value="/usr/bin/say"),
            mock.patch.object(tts, "_start") as start,
        ):
            tts.find_backend()("-v hello")
        start.assert_called_once_with(["/usr/bin/say", "-f", "-"], "-v hello")

    def test_real_process(self):
        import sys

        process = tts._start([sys.executable, "-c", "import sys; sys.stdin.read()"], "سلام")
        self.assertEqual(process.wait(10), 0)
