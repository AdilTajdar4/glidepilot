import base64
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from glidepilot.config import Config, ConfigError
from glidepilot.platform.base import EncodedImage
from glidepilot.providers import PRESETS, create_provider
from glidepilot.providers.base import HttpTransport, ProviderError, is_local_url
from tests.support import IMAGE, IsolatedTest, act

CLICK = act("click", target="Save", x=500, y=250)
IMAGE_64 = base64.b64encode(IMAGE.data).decode()


class FakeTransport:
    """Replays responses and records requests. An exception instance is raised."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def request(self, method, url, headers, body, timeout):
        self.requests.append((method, url, headers, json.loads(json.dumps(body))))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def ollama_reply(text, **extra):
    return {"message": {"role": "assistant", "content": text}, "done": True, **extra}


def gemini_reply(text, reason="STOP"):
    parts = [{"text": "pondering", "thought": True}, {"text": text}]
    return {"candidates": [{"content": {"parts": parts}, "finishReason": reason}]}


def openai_reply(text, reason="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": reason}]}


def anthropic_reply(text, reason="end_turn"):
    content = [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}]
    return {"content": content, "stop_reason": reason}


class ProviderTest(IsolatedTest):
    def provider(self, name, *responses, **settings):
        self.transport = FakeTransport(*responses)
        key = {"api_keys": {name: "k-123"}}
        return create_provider(Config(provider=name, **{**key, **settings}), self.transport)

    def ask(self, provider, image=IMAGE):
        self.sleeps = []
        return provider.next_action("SYSTEM", "PROMPT", image, sleep=self.sleeps.append)

    def test_ollama(self):
        provider = self.provider(
            "ollama", ollama_reply(CLICK), model="llama3.2-vision", api_keys={}
        )
        action = self.ask(provider)
        self.assertEqual((action.type, action.x, action.y), ("click", 500, 250))
        method, url, headers, body = self.transport.requests[0]
        self.assertEqual((method, url), ("POST", "http://localhost:11434/api/chat"))
        self.assertNotIn("Authorization", headers)
        self.assertEqual(body["messages"][0], {"role": "system", "content": "SYSTEM"})
        self.assertEqual(body["messages"][1]["images"], [IMAGE_64])
        self.assertIs(body["stream"], False)
        self.assertIn("anyOf", body["format"])

    def test_gemini(self):
        provider = self.provider("gemini", gemini_reply(CLICK), model="gemini-2.5-flash")
        self.assertEqual(self.ask(provider).target, "Save")
        _, url, headers, body = self.transport.requests[0]
        self.assertTrue(url.endswith("/v1beta/models/gemini-2.5-flash:generateContent"))
        self.assertNotIn("k-123", url)
        self.assertEqual(headers["x-goog-api-key"], "k-123")
        self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "SYSTEM")
        inline = body["contents"][0]["parts"][0]["inlineData"]
        self.assertEqual(inline, {"mimeType": "image/jpeg", "data": IMAGE_64})
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")

    def test_openai_compatible(self):
        for name in ("openrouter", "openai", "deepseek", "groq", "lmstudio", "vllm", "custom"):
            with self.subTest(name):
                base = {"base_url": "http://box:9/v1/"} if name == "custom" else {}
                provider = self.provider(name, openai_reply(CLICK), model="m", **base)
                self.assertEqual(self.ask(provider).type, "click")
                _, url, headers, body = self.transport.requests[0]
                root = base.get("base_url") or PRESETS[name].base_url
                self.assertEqual(url, root.rstrip("/") + "/chat/completions")
                self.assertEqual(headers["Authorization"], "Bearer k-123")
                image = body["messages"][1]["content"][1]["image_url"]["url"]
                self.assertEqual(image, f"data:image/jpeg;base64,{IMAGE_64}")

    def test_openai_format_steps_down_and_is_remembered(self):
        rejected = ProviderError("HTTP 400: response_format is not supported", status=400)
        provider = self.provider(
            "custom", rejected, rejected, openai_reply(CLICK), openai_reply(CLICK),
            model="m", base_url="http://box/v1",
        )  # fmt: skip
        self.ask(provider)
        self.ask(provider)
        formats = [r[3].get("response_format", {}).get("type") for r in self.transport.requests]
        self.assertEqual(formats, ["json_schema", "json_object", None, None])

    def test_other_bad_requests_are_not_retried(self):
        provider = self.provider("openai", ProviderError("HTTP 400: image too big", status=400))
        with self.assertRaisesRegex(ProviderError, "too big"):
            self.ask(provider)

    def test_anthropic_uses_pixels_and_structured_output(self):
        reply = anthropic_reply(act("click", target="Save", x=999, y=0))
        provider = self.provider("anthropic", reply, effort="low")
        action = self.ask(provider)
        self.assertEqual((action.x, action.y), (1000, 0))
        _, url, headers, body = self.transport.requests[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers["x-api-key"], "k-123")
        self.assertIn("anthropic-version", headers)
        self.assertEqual(body["system"], "SYSTEM")
        self.assertEqual(body["messages"][0]["content"][0]["source"]["data"], IMAGE_64)
        self.assertEqual(body["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(body["output_config"]["effort"], "low")
        for unsupported in ("temperature", "top_p", "tool_choice", "thinking"):
            self.assertNotIn(unsupported, body)

    def test_malformed_output_is_corrected(self):
        makers = {
            "ollama": ollama_reply, "gemini": gemini_reply, "openai": openai_reply,
            "anthropic": anthropic_reply,
        }  # fmt: skip
        for name, make in makers.items():
            with self.subTest(name):
                broken = act("click", target="Save", x=5)
                provider = self.provider(
                    name, make("no idea"), make(broken), make(CLICK), model="m"
                )
                self.assertEqual(self.ask(provider).type, "click")
                self.assertEqual(len(self.transport.requests), 3)
                last = json.dumps(self.transport.requests[2][3])
                self.assertIn("no idea", last)
                self.assertIn("no JSON object", last)
                self.assertIn("needs both", last)

    def test_gives_up_after_three_malformed_replies(self):
        provider = self.provider("ollama", *[ollama_reply("nope")] * 3)
        with self.assertRaisesRegex(ProviderError, "after 3 attempts"):
            self.ask(provider)
        self.assertEqual(self.transport.responses, [])

    def test_truncated_output_is_retried(self):
        cases = {
            "ollama": ollama_reply(CLICK, done_reason="length"),
            "gemini": gemini_reply(CLICK, "MAX_TOKENS"),
            "openai": openai_reply(CLICK, "length"),
            "anthropic": anthropic_reply(CLICK, "max_tokens"),
        }
        makers = {"ollama": ollama_reply, "gemini": gemini_reply, "openai": openai_reply,
                  "anthropic": anthropic_reply}  # fmt: skip
        for name, cut in cases.items():
            with self.subTest(name):
                self.ask(self.provider(name, cut, makers[name](CLICK), model="m"))
                self.assertEqual(len(self.transport.requests), 2)

    def test_refusals_are_reported_not_retried(self):
        cases = {
            "gemini": {"promptFeedback": {"blockReason": "SAFETY"}},
            "openai": {"choices": [{"message": {"refusal": "I cannot help"}}]},
            "anthropic": {"content": [], "stop_reason": "refusal", "stop_details": None},
        }
        for name, reply in cases.items():
            with self.subTest(name), self.assertRaisesRegex(ProviderError, "declined"):
                self.ask(self.provider(name, reply))

    def test_unexpected_shapes_become_provider_errors(self):
        for name in ("ollama", "gemini", "openai", "anthropic"):
            for reply in (
                {},
                [],
                None,
                {"candidates": [1]},
                {"choices": [None]},
                {"message": 3},
            ):
                with self.subTest(name=name, reply=reply), self.assertRaises(ProviderError):
                    self.ask(self.provider(name, reply))

    def test_transient_errors_are_retried_with_backoff(self):
        busy = ProviderError("busy", status=503, retryable=True)
        limited = ProviderError("slow down", status=429, retryable=True, retry_after=7)
        self.ask(self.provider("ollama", busy, limited, ollama_reply(CLICK)))
        self.assertEqual(self.sleeps, [1.0, 7])

    def test_long_quota_waits_and_bad_keys_fail_at_once(self):
        for error in (
            ProviderError("daily quota", status=429, retryable=True, retry_after=3600),
            ProviderError("bad key", status=401),
        ):
            with self.assertRaises(ProviderError):
                self.ask(self.provider("gemini", error))
            self.assertEqual(self.sleeps, [])

    def test_openrouter_errors_inside_http_200(self):
        error = {"error": {"code": 429, "message": "upstream busy"}}
        self.ask(self.provider("openrouter", error, openai_reply(CLICK)))
        self.assertEqual(len(self.sleeps), 1)

    def test_coordinate_space_follows_the_model(self):
        def space(name, model, **kw):
            return self.provider(name, model=model, **kw).coordinates

        self.assertEqual(space("ollama", "qwen2.5vl"), "pixel")
        self.assertEqual(space("openrouter", "qwen/qwen-2.5-vl-72b"), "pixel")
        self.assertEqual(space("ollama", "qwen3-vl:4b"), "normalized")
        self.assertEqual(space("gemini", "gemini-2.5-pro"), "normalized")
        self.assertEqual(space("anthropic", "claude-opus-5-6"), "pixel")
        self.assertEqual(space("ollama", "qwen2.5vl", coordinates="normalized"), "normalized")

    def test_qwen_pixels_are_mapped_through_the_sent_size(self):
        reply = ollama_reply(act("click", target="Save", x=644, y=364))
        provider = self.provider("ollama", reply, model="qwen2.5vl:3b")
        width, height = provider.image_size(1920, 1080, 1280)
        self.assertEqual((width % 28, height % 28), (0, 0))
        action = self.ask(provider, EncodedImage(b"x", "image/jpeg", width, height))
        self.assertAlmostEqual(action.x, 500, delta=1)
        self.assertAlmostEqual(action.y, 500, delta=1)

    def test_checks(self):
        tags = {"models": [{"name": "qwen2.5vl:latest"}]}
        self.assertIn(
            "ready", self.provider("ollama", tags, {"capabilities": ["vision"]}).check()
        )
        with self.assertRaisesRegex(ProviderError, "ollama pull"):
            self.provider("ollama", {"models": []}).check()
        with self.assertRaisesRegex(ProviderError, "cannot see"):
            self.provider("ollama", tags, {"capabilities": ["completion"]}).check()
        with self.assertRaisesRegex(ProviderError, "Is Ollama running"):
            self.provider("ollama", ProviderError("Cannot reach localhost:11434")).check()
        with self.assertRaisesRegex(ProviderError, "GEMINI_API_KEY"):
            self.provider("gemini", api_keys={}).check()
        self.assertIn("key works", self.provider("anthropic", {"id": "x"}).check())
        self.assertIn(
            "lists", self.provider("openai", {"data": [{"id": "m"}]}, model="m").check()
        )
        with self.assertRaisesRegex(ProviderError, "does not list"):
            self.provider("openai", {"data": [{"id": "z"}]}, model="m").check()

    def test_factory_errors(self):
        for config in (Config(provider="nope"), Config(provider="custom", model="m"),
                       Config(provider="lmstudio")):  # fmt: skip
            with self.assertRaises(ConfigError):
                create_provider(config)

    def test_environment_key_wins(self):
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "from-env"}):
            self.assertEqual(self.provider("gemini").api_key, "from-env")


class HttpTransportTest(unittest.TestCase):
    """The real transport against a real local HTTP server."""

    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers["Content-Length"])
                cls.seen.append((self.path, dict(self.headers), self.rfile.read(size)))
                status, headers, body = cls.replies[self.path]
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        cls.seen = []
        cls.replies = {
            "/ok": (200, {}, b'{"a": 1}'),
            "/html": (200, {}, b"<html>"),
            "/redirect": (302, {"Location": "/ok"}, b""),
            "/limited": (429, {"Retry-After": "12"}, b'{"error": {"message": "slow\\ndown"}}'),
            "/list": (400, {}, b'[{"error": {"message": "wrapped"}}]'),
            "/broken": (500, {"Retry-After": "Wed, 21 Oct"}, b"oops"),
        }
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, args=(0.01,), daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, path):
        return HttpTransport().request("POST", self.base + path, {"X-Key": "s"}, {"b": 2}, 5)

    def test_success(self):
        self.assertEqual(self.post("/ok"), {"a": 1})
        path, headers, body = self.seen[-1]
        self.assertEqual((path, headers["X-Key"], json.loads(body)), ("/ok", "s", {"b": 2}))

    def test_redirects_are_refused_so_keys_do_not_travel(self):
        before = len(self.seen)
        with self.assertRaises(ProviderError) as caught:
            self.post("/redirect")
        self.assertEqual(caught.exception.status, 302)
        self.assertEqual(len(self.seen), before + 1)

    def test_error_details(self):
        with self.assertRaisesRegex(ProviderError, "slow down") as caught:
            self.post("/limited")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.retry_after, 12)
        with self.assertRaisesRegex(ProviderError, "wrapped") as caught:
            self.post("/list")
        self.assertFalse(caught.exception.retryable)
        with self.assertRaisesRegex(ProviderError, "oops") as caught:
            self.post("/broken")
        self.assertIsNone(caught.exception.retry_after)

    def test_bad_replies_and_addresses(self):
        with self.assertRaisesRegex(ProviderError, "JSON"):
            self.post("/html")
        with self.assertRaisesRegex(ProviderError, "http://"):
            HttpTransport().request("GET", "file:///etc/passwd", {}, None, 5)
        with self.assertRaisesRegex(ProviderError, "Cannot reach"):
            HttpTransport().request("GET", "http://127.0.0.1:1/", {}, None, 5)

    def test_local_addresses(self):
        for url in ("http://localhost:1", "http://127.0.0.1", "http://[::1]:5"):
            self.assertTrue(is_local_url(url))
        for url in ("http://192.168.1.5", "https://localhost.evil.example"):
            self.assertFalse(is_local_url(url))
