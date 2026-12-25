import threading
import time
import unittest
from unittest.mock import call, patch

from glidepilot import corner_app, voice
from glidepilot import fast_router as router
from glidepilot.config import Config
from glidepilot.providers import PRESETS, create_provider
from tests.test_providers import FakeTransport, openai_reply


class RouterTests(unittest.TestCase):
    def test_global_commands(self):
        for phrase, kind, value in [
            ("Lütfen YouTube’da Türkçe Pop çal", "play", "Türkçe Pop"),
            ("reproduce Jazz en YouTube, por favor", "play", "Jazz"),
            ("Chrome aç", "open", "chrome.exe"),
            ("YouTube aç", "open", "https://www.youtube.com/"),
            ("SESİ KIS", "control", "volumedown"),
            ("sesi kıs", "control", "volumedown"),
            ("sesi aç", "control", "volumeup"),
            ("kapat", "control", "alt f4"),
            ("aşağı kaydır", "control", "down"),
            ("Google’da İzmir ara", "search", "İzmir"),
            ("abre Chrome", "open", "chrome.exe"),
            ("abre YouTube", "open", "https://www.youtube.com/"),
            ("busca en Google", "open", "https://www.google.com/"),
            ("busca en Google Málaga", "search", "Málaga"),
            ("baja el volumen", "control", "volumedown"),
            ("cierra la ventana", "control", "alt f4"),
            ("abra o Chrome", "open", "chrome.exe"),
            ("aumente o volume", "control", "volumeup"),
            ("pesquise São Paulo no YouTube", "videos", "São Paulo"),
            ("ouvre la calculatrice", "open", "calc.exe"),
            ("ferme la fenêtre", "control", "alt f4"),
            ("cherche Étretat sur Google", "search", "Étretat"),
            ("öffne den Taschenrechner", "open", "calc.exe"),
            ("scrolle nach oben", "control", "up"),
            ("suche auf YouTube nach Köln", "videos", "Köln"),
            ("Открой Хром", "open", "chrome.exe"),
            ("прокрути вниз", "control", "down"),
            ("найди в гугле Москву", "search", "Москву"),
            ("打开谷歌浏览器", "open", "chrome.exe"),
            ("调低音量", "control", "volumedown"),
            ("在YouTube搜索北京夜景", "videos", "北京夜景"),
        ]:
            with self.subTest(phrase=phrase):
                command = router.route(phrase)
                self.assertEqual((command.kind, command.value), (kind, value))

    def test_global_whole_commands_only(self):
        for phrase in (
            "Google Chrome açma",
            "Chrome açma",
            "no cierres la ventana",
            "打开计算器然后关闭窗口",
            "открой cmd.exe",
        ):
            self.assertIsNone(router.route(phrase), phrase)

    def test_apps(self):
        for name, expected in [
            ("Chrome", "chrome.exe"),
            ("YouTube", "youtube.com"),
            ("WhatsApp Web", "web.whatsapp.com"),
            ("WhatsApp App", "whatsapp:"),
            ("Gmail", "mail.google"),
            ("ChatGPT", "chatgpt.com"),
            ("DeepSeek", "chat.deepseek"),
            ("Notepad", "notepad.exe"),
            ("Calculator", "calc.exe"),
            ("File Explorer", "explorer.exe"),
            ("VS Code", "vscode:"),
            ("Terminal", "wt.exe"),
            ("Settings", "ms-settings:"),
            ("Task Manager", "taskmgr.exe"),
        ]:
            with self.subTest(name=name):
                self.assertIn(expected, router.route("Please open " + name + ".").value)

    def test_languages(self):
        for phrase, expected in [
            ("Chrome kholo", "chrome.exe"),
            ("YouTube chalao", "https://www.youtube.com/"),
            ("volume kam karo", "volumedown"),
            ("band karo", "alt f4"),
            ("neeche scroll karo", "down"),
            ("کروم کھولو\u06d4", "chrome.exe"),
            ("یوٹیوب چلاؤ", "https://www.youtube.com/"),
            ("آواز کم کرو", "volumedown"),
            ("نیچے اسکرول کرو", "down"),
            ("क्रॉम खोलो", "chrome.exe"),
            ("यूट्यूब चलाओ।", "https://www.youtube.com/"),
            ("नीचे स्क्रॉल करो", "down"),
            ("टैब बंद करो", "ctrl w"),
            ("افتح كروم", "chrome.exe"),
            ("ارفع الصوت", "volumeup"),
            ("مرر لأسفل", "down"),
            ("أغلق النافذة", "alt f4"),
            ("打开记事本", "notepad.exe"),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(router.route(phrase).value, expected)

    def test_queries(self):
        for phrase, kind, query in [
            ("YouTube pe Jazz chalao", "play", "Jazz"),
            ("play Jazz on YouTube", "play", "Jazz"),
            ("یوٹیوب پر غزل چلاؤ", "play", "غزل"),
            ("यूट्यूब पर गीत चलाओ", "play", "गीत"),
            ("شغل موسيقى على يوتيوب", "play", "موسيقى"),
            ("Google pe Cats search karo", "search", "Cats"),
            ("search C++ & C#", "search", "C++ & C#"),
            ("ابحث عن طقس", "search", "طقس"),
        ]:
            cmd = router.route(phrase)
            self.assertEqual((cmd.kind, cmd.value), (kind, query))
        with patch.object(router.os, "startfile", create=True) as start:
            router.execute(router.route("search C++ & C#"))
            start.assert_called_once_with(router.GOOGLE + "C%2B%2B+%26+C%23")

    def test_controls(self):
        for phrase in (
            "close tab",
            "close window",
            "next tab",
            "previous tab",
            "new tab",
            "minimize",
            "maximize",
            "switch window",
            "go back",
            "go forward",
            "refresh",
            "scroll up",
            "scroll down",
            "copy",
            "paste",
            "undo",
            "select all",
            "screenshot",
            "volume up",
            "volume down",
            "mute",
            "play/pause",
            "lock screen",
        ):
            self.assertEqual(router.route(phrase).kind, "control")
        with patch.object(router, "Win32Input") as driver:
            router.execute(router.route("previous tab"))
            self.assertEqual(
                driver.return_value.method_calls,
                [
                    call.key_down("ctrl"),
                    call.key_down("shift"),
                    call.key_down("tab"),
                    call.key_up("tab"),
                    call.key_up("shift"),
                    call.key_up("ctrl"),
                ],
            )
            router.execute(router.route('type "سلام  नमस्ते 🐈"'))
            driver.return_value.type_text.assert_called_once_with("سلام  नमस्ते 🐈")

    def test_fallback(self):
        for task in [
            "",
            "do not lock screen",
            "open chrome then search",
            "close tab and copy",
            "search Paris then open maps",
            "Chrome kholo phir copy karo",
            'type "a\nb"',
        ]:
            self.assertIsNone(router.route(task))

    @patch.object(corner_app.config, "read_file", return_value={})
    @patch.object(corner_app, "preferences", side_effect=AssertionError)
    def test_local_before_preferences(self, preferences, read):
        c = corner_app.Controller()
        with patch.object(router, "execute", return_value="✓ Copy"):
            c.submit("copy")
            self.assertEqual(c.status, "✓ Copy")
        gate = threading.Event()
        with (
            patch.object(router, "playback", side_effect=lambda q: gate.wait(2)),
            patch.object(router.os, "startfile", create=True) as execute,
        ):
            start = time.perf_counter()
            c.submit("play Jazz on YouTube")
            self.assertLess(time.perf_counter() - start, 0.1)
            self.assertIn("YouTube", c.status)
            c.stop()
            gate.set()
            c.local.get(timeout=2)
            execute.assert_not_called()

    def test_languages_and_presets(self):
        self.assertEqual(
            list(voice.LANGUAGES.values()),
            [
                "auto",
                "en-US",
                "ur-PK",
                "hi-IN",
                "ar-SA",
                "es-ES",
                "fr-FR",
                "zh-CN",
                "de-DE",
                "tr-TR",
                "pt-BR",
                "ru-RU",
            ],
        )
        with patch.object(voice, "_model") as model:
            model.return_value.transcribe.return_value = (
                [type("Segment", (), {"text": " اردو "})()],
                None,
            )
            for lang in voice.LANGUAGES.values():
                self.assertEqual(voice.transcribe([], language=lang), "اردو")
                self.assertEqual(
                    model.return_value.transcribe.call_args.kwargs["language"],
                    None if lang == "auto" else lang[:2],
                )
        for name in ("ollama", "gemini", "groq", "openrouter", "deepseek"):
            self.assertIn(name, corner_app.PROVIDERS.values())
            self.assertTrue(PRESETS[name].model)
        self.assertTrue(PRESETS["openrouter"].model.endswith(":free"))
        self.assertEqual(PRESETS["groq"].base_url, "https://api.groq.com/openai/v1")
        transport = FakeTransport(openai_reply("Plan"))
        provider = create_provider(
            Config(provider="deepseek", api_keys={"deepseek": "test"}), transport
        )
        self.assertEqual(provider.plan("help me"), "Plan")
        _, url, _, body = transport.requests[0]
        self.assertEqual(url, "https://api.deepseek.com/v1/chat/completions")
        self.assertNotIn("image_url", str(body))

    @patch.object(corner_app.config, "read_file", return_value={"language": "ur-PK"})
    def test_unicode_voice_to_local(self, read):
        c = corner_app.Controller()
        with (
            patch.object(c.speech, "listen") as listen,
            patch.object(router, "execute", return_value="✓ Volume down") as run,
        ):
            c.mic()
            listen.assert_called_once_with("ur-PK")
            c.speech.events.put((c.speech.process, "text:آواز کم کرو"))
            c.poll()
            run.assert_called_once_with(router.route("volume down"))
            self.assertEqual(c.status, "✓ Volume down")

    def test_plan_without_capture(self):
        settings = Config(provider="deepseek", api_keys={"deepseek": "test"})
        with (
            patch.object(corner_app.config, "read_file", return_value={}),
            patch.object(corner_app, "preferences", return_value=settings),
            patch.object(corner_app, "open_desktop", side_effect=AssertionError),
            patch.object(corner_app, "create_provider") as factory,
        ):
            c = corner_app.Controller()
            c.mode = corner_app.GUIDE  # Act is the default and runs the hybrid operator
            factory.return_value.plan.return_value = "First, open Settings."
            c.submit("Explain how to change my theme")
            deadline = time.monotonic() + 2
            while c.pending is None and time.monotonic() < deadline:
                c.poll()
                time.sleep(0.001)
            self.assertEqual(c.pending, {"kind": "plan", "question": "First, open Settings."})
            c.stop()
            self.assertFalse(c.busy)


class SpokenVariantTests(unittest.TestCase):
    def test_aliases_are_unambiguous(self):
        for table in (router._APPS, router._CONTROLS):
            for target, names in table.items():
                for alias in names.split("|"):
                    with self.subTest(alias=alias):
                        self.assertEqual(router.route(alias).value, target)

    def test_spelling_politeness_and_punctuation(self):
        for phrase, expected in [
            ("Please, open Chrome.", "chrome.exe"),
            ("open the calculator, please", "calc.exe"),
            ("Chrome, kholo.", "chrome.exe"),
            ("zara chrome ko khol dein", "chrome.exe"),
            ("google kholo", "https://www.google.com/"),
            ("awaaz kam kar do", "volumedown"),
            ("volume barha do", "volumeup"),
            ("refresh the page", "f5"),
            ("\u200fکروم کھول دیں\u06d4", "chrome.exe"),
            ("كروم کھولو", "chrome.exe"),
            ("آواز بڑھاو", "volumeup"),
            ("آواز کم کر دیں", "volumedown"),
            ("आवाज़ बढ़ाओ", "volumeup"),
            ("आवाज\u093c बंद कर दो", "mute"),
            ("टैब बंद करें", "ctrl w"),
            ("اِفتح تطبيق الحاسبة", "calc.exe"),
            ("افتح الاعدادات", "ms-settings:"),
            ("打开 Chrome。", "chrome.exe"),
        ]:
            with self.subTest(phrase=phrase):
                command = router.route(phrase)
                self.assertIsNotNone(command)
                self.assertEqual(command.value, expected)

    def test_queries_keep_their_spelling(self):
        for phrase, kind, query in [
            ("search for résumé tips, please", "search", "résumé tips"),
            ("search aawaaz lyrics", "search", "aawaaz lyrics"),
            ("search قهوةٌ", "search", "قهوةٌ"),
            ("ابحث عن أخبار اليوم", "search", "أخبار اليوم"),
            ("search cats on YouTube", "videos", "cats"),
            ("YouTube pe cats search karo", "videos", "cats"),
            ("YouTube pe Atif Aslam laga do", "play", "Atif Aslam"),
            ("यूट्यूब पर क़व्वाली चला दो", "play", "क़व्वाली"),
            ("search for a door mat on Google", "search", "a door mat"),
        ]:
            with self.subTest(phrase=phrase):
                command = router.route(phrase)
                self.assertEqual((command.kind, command.value), (kind, query))

    def test_instructions_are_not_searched(self):
        for phrase in (
            "google chrome band karo",
            "google pe jao",
            "search karo",
            "YouTube pe jazz mat chalao",
            "Chrome mat kholo",
            "a" * 5000,
        ):
            self.assertIsNone(router.route(phrase), phrase[:40])

    def test_typing_keeps_joiners(self):
        for text in ("می\u200cہم", "👨\u200d👩\u200d👧"):
            self.assertEqual(router.route(f'type "{text}"').value, text)
        self.assertEqual(router.route('"سلام" لکھو').value, "سلام")
        self.assertEqual(router.route("please type hello").value, "hello")

    def test_missing_app_is_explained(self):
        with (
            patch.object(router.os, "startfile", create=True, side_effect=FileNotFoundError),
            self.assertRaisesRegex(router.PlatformError, "Chrome could not be opened"),
        ):
            router.execute(router.route("open chrome"))

    def test_scroll_with_pointer_on_widget(self):
        for on_widget in (False, True):
            with (
                patch.object(router, "Win32Input") as driver,
                patch.object(router, "load_user32"),
                patch.object(router, "_pointer_on_widget", return_value=on_widget),
            ):
                router.execute(router.route("scroll down"))
                expected = (
                    [call.key_down("pagedown"), call.key_up("pagedown")]
                    if on_widget
                    else [call.scroll(0, -5)]
                )
                self.assertEqual(driver.return_value.method_calls, expected)

    def test_desktop_is_never_closed(self):
        def name_desktop(handle, buffer, size):
            buffer.value = "Progman"

        with (
            patch.object(router, "Win32Input") as driver,
            patch.object(router, "load_user32") as load,
        ):
            load.return_value.GetForegroundWindow.return_value = 7
            load.return_value.GetClassNameW.side_effect = name_desktop
            for phrase in ("close window", "minimize"):
                with self.assertRaises(router.PlatformError):
                    router.execute(router.route(phrase))
            driver.return_value.key_down.assert_not_called()
            load.return_value.ShowWindow.assert_not_called()
