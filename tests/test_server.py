import http.client
import json
import re
import socket
import threading
import time
import unittest

from glidepilot.config import Config
from glidepilot.platform.mock import MockDesktop
from glidepilot.server import (
    Access,
    ApiError,
    Preview,
    RunManager,
    Server,
    host_allowed,
    load_page,
)
from tests.support import IsolatedTest, ScriptedProvider, act, center

M = MockDesktop()


class ServerTest(IsolatedTest):
    lan = True

    def serve(self, replies=(), **settings):
        self.mock = MockDesktop()
        desktop = self.mock.desktop()
        options = {"start_delay": 0, "settle_delay": 0, "overlay": False, **settings}
        self.runs = RunManager(desktop, ScriptedProvider(replies), Config(**options))
        self.access = Access(self.lan)
        self.server = Server(("127.0.0.1", 0), self.runs, Preview(desktop, 0), self.access)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.token = self.access.local_token
        self.addCleanup(self.close)

    def close(self):
        self.runs.stop()
        self.runs.join(3)
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, body=None, token=True, headers=None, raw=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        send = {"Content-Type": "application/json"} if method == "POST" else {}
        if token:
            send["Authorization"] = f"Bearer {self.token if token is True else token}"
        send.update(headers or {})
        data = raw if raw is not None else json.dumps(body or {}) if method == "POST" else None
        connection.request(method, path, data, send)
        response = connection.getresponse()
        content = response.read()
        self.response = response
        if response.headers.get_content_type() == "application/json":
            return response.status, json.loads(content)
        return response.status, content

    def state(self):
        return self.call("GET", "/api/state")[1]

    def pending(self, kind):
        def look():
            pending = self.state()["pending"]
            return pending if pending and pending["kind"] == kind else None

        return self.wait_until(look, f"a pending {kind}")

    def finished(self):
        return self.wait_until(lambda: self.state()["result"], "the result")

    def start(self, mode="act"):
        self.assertEqual(
            self.call("POST", "/api/task", {"task": "Do it", "mode": mode})[0], 200
        )


class AccessTest(ServerTest):
    def test_every_api_needs_a_token(self):
        self.serve()
        for method, path in (
            ("GET", "/api/state"), ("GET", "/api/screen"), ("POST", "/api/task"),
            ("POST", "/api/stop"), ("POST", "/api/approve"), ("POST", "/api/answer"),
            ("POST", "/api/next"),
        ):  # fmt: skip
            for token in (False, "wrong"):
                with self.subTest(path=path, token=token):
                    self.assertEqual(self.call(method, path, token=token)[0], 401)

    def test_pairing(self):
        self.serve()
        pin = self.access.pin
        self.assertRegex(pin, r"^\d{6}$")
        status, data = self.call("POST", "/api/pair", {"pin": pin}, token=False)
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", "/api/state", token=data["token"])[0], 200)
        # Only this computer may see the next PIN, and a PIN works once.
        self.assertNotIn("pairing", self.call("GET", "/api/state", token=data["token"])[1])
        self.assertEqual(self.state()["pairing"]["pin"], self.access.pin)
        with self.assertRaises(ApiError):
            for _ in range(2):  # a fresh random PIN could equal the old one, but not twice
                self.access.pair(pin)

    def test_brute_force_is_locked_out(self):
        now = [0.0]
        shown = []
        access = Access(True, clock=lambda: now[0], on_new_pin=shown.append)
        first = access.pin
        wrong = "000000" if first != "000000" else "111111"
        for _ in range(5):
            with self.assertRaises(ApiError) as caught:
                access.pair(wrong)
            self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(ApiError) as caught:
            access.pair(access.pin)
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(shown, [access.pin])
        now[0] = 61
        self.assertTrue(access.pair(access.pin))

    def test_bad_pair_requests(self):
        self.serve()
        self.assertEqual(self.call("POST", "/api/pair", {"pin": 5}, token=False)[0], 400)
        self.assertEqual(self.call("POST", "/api/pair", {"pin": "\u0661"}, token=False)[0], 403)

    def test_other_websites_are_refused(self):
        self.serve()
        evil = {"Origin": "http://evil.example"}
        self.assertEqual(self.call("POST", "/api/stop", headers=evil)[0], 403)
        rebind = {"Host": "evil.example"}
        self.assertEqual(self.call("GET", "/api/health", headers=rebind)[0], 403)
        same = {"Origin": f"http://127.0.0.1:{self.server.port}"}
        self.assertEqual(self.call("POST", "/api/stop", headers=same)[0], 200)

    def test_host_rules(self):
        names = frozenset({"localhost", "mypc"})
        for host in ("localhost:1", "192.168.1.9:8760", "[::1]:8760", "MyPC:8760"):
            self.assertTrue(host_allowed(host, names), host)
        for host in (
            "",
            "evil.example",
            "localhost.evil.example",
            "192.168.1.9.nip.io",
            "[bad",
        ):
            self.assertFalse(host_allowed(host, names), host)

    def test_malformed_requests(self):
        self.serve()
        path = "/api/task"
        self.assertEqual(self.call("POST", path, raw="{nope")[0], 400)
        self.assertEqual(self.call("POST", path, raw="[1]")[0], 400)
        self.assertEqual(self.call("POST", path, {"task": 5, "mode": "act"})[0], 400)
        self.assertEqual(self.call("POST", path, {"task": " ", "mode": "act"})[0], 400)
        self.assertEqual(self.call("POST", path, {"task": "x", "mode": "yolo"})[0], 400)
        self.assertEqual(self.call("POST", path, {"task": "x" * 5000, "mode": "act"})[0], 400)
        self.assertEqual(
            self.call("POST", path, headers={"Content-Type": "text/plain"})[0], 415
        )
        self.assertEqual(
            self.call("POST", path, headers={"Content-Length": "99999999"})[0], 413
        )
        self.assertEqual(self.call("GET", "/api/state?since=x&wait=nan")[0], 200)
        self.assertEqual(self.call("GET", "/../config.json")[0], 404)

    def test_silent_connection_does_not_block_others(self):
        self.serve()
        with socket.create_connection(("127.0.0.1", self.server.port)):
            self.assertEqual(self.call("GET", "/api/health", token=False)[0], 200)


class LocalOnlyTest(ServerTest):
    lan = False

    def test_pairing_is_off(self):
        self.serve()
        self.assertEqual(self.call("POST", "/api/pair", {"pin": ""}, token=False)[0], 403)
        self.assertIs(self.call("GET", "/api/health", token=False)[1]["pairing"], False)
        self.assertNotIn("pairing", self.state())


class PageTest(ServerTest):
    def test_page_and_headers(self):
        self.serve()
        status, page = self.call("GET", "/", token=False)
        self.assertEqual(status, 200)
        self.assertIn(b"GlidePilot", page)
        policy = self.response.headers["Content-Security-Policy"]
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertNotIn("unsafe", policy)
        self.assertEqual(self.response.headers["X-Content-Type-Options"], "nosniff")

    def test_page_is_self_contained(self):
        page = load_page()[0].decode()
        page = page.replace("http://www.w3.org/2000/svg", "")
        self.assertIsNone(re.search(r"(src|href)=[\"']?(https?:)?//", page))
        self.assertNotRegex(page, r"<[^>]+\sstyle=")  # would be blocked by the policy

    def test_screen(self):
        self.serve()
        status, data = self.call("GET", "/api/screen")
        self.assertEqual(status, 200)
        self.assertTrue(data.startswith((b"\xff\xd8", b"\x89PNG")))


class RunTest(ServerTest):
    send = act("click", target="Send button", **center(M.SEND, M))

    def test_approve_from_the_remote(self):
        self.serve([self.send, act("done", text="Sent")])
        self.start()
        pending = self.pending("approval")
        self.assertIn("Send button", pending["step"]["description"])
        self.assertIsNone(self.mock.sent)
        for body, status in (({"id": "stale", "approve": True}, 409),
                             ({"id": pending["id"], "approve": "yes"}, 400)):  # fmt: skip
            self.assertEqual(self.call("POST", "/api/approve", body)[0], status)
        # An approval cannot be answered through another endpoint.
        self.assertEqual(self.call("POST", "/api/next", {"id": pending["id"]})[0], 409)
        self.assertIsNone(self.mock.sent)
        body = {"id": pending["id"], "approve": True}
        self.assertEqual(self.call("POST", "/api/approve", body)[0], 200)
        self.assertEqual(self.finished(), {"status": "done", "message": "Sent"})
        self.assertIsNotNone(self.mock.sent)
        self.assertEqual(self.state()["steps"][0]["outcome"], "done")

    def test_deny_from_the_remote(self):
        self.serve([self.send, act("done", text="Skipped it", success=False)])
        self.start()
        body = {"id": self.pending("approval")["id"], "approve": False}
        self.call("POST", "/api/approve", body)
        self.assertEqual(self.finished()["status"], "failed")
        self.assertIsNone(self.mock.sent)
        self.assertEqual(self.state()["steps"][0]["outcome"], "refused")

    def test_unanswered_approval_counts_as_refused(self):
        self.serve([self.send], approval_timeout=0.1)
        self.start()
        self.finished()
        self.assertIsNone(self.mock.sent)

    def test_stop_button(self):
        self.serve([act("wait", seconds=30)])
        self.start()
        self.wait_until(lambda: self.state()["steps"], "the first step")
        self.assertEqual(self.call("POST", "/api/task", {"task": "b", "mode": "act"})[0], 409)
        started = time.monotonic()
        self.assertEqual(self.call("POST", "/api/stop")[1], {"stopped": True})
        self.assertEqual(self.finished()["status"], "stopped")
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.call("POST", "/api/stop")[1], {"stopped": False})

    def test_stop_during_approval(self):
        self.serve([self.send])
        self.start()
        self.pending("approval")
        self.call("POST", "/api/stop")
        self.assertEqual(self.finished()["status"], "stopped")
        self.assertIsNone(self.mock.sent)

    def test_guide_mode(self):
        self.serve([self.send, act("done", text="Guided")])
        self.start("guide")
        pending = self.pending("guide")
        self.assertIn("x", pending["step"]["action"])
        self.call("POST", "/api/next", {"id": pending["id"]})
        self.assertEqual(self.finished()["status"], "done")
        self.assertEqual(self.mock.events, [])

    def test_question(self):
        self.serve([act("ask_user", text="Which file?")])
        self.start()
        pending = self.pending("question")
        self.assertEqual(pending["question"], "Which file?")
        self.call("POST", "/api/answer", {"id": pending["id"], "text": "notes.txt"})
        self.finished()

    def test_a_second_task_starts_clean(self):
        self.serve([act("done", text="one"), act("done", text="two")])
        for message in ("one", "two"):
            self.start()
            self.wait_until(
                lambda message=message: (
                    (self.state()["result"] or {}).get("message") == message
                ),
                message,
            )

    def test_long_poll_returns_on_change(self):
        self.serve([act("done", text="x")])
        version = self.state()["version"]
        threading.Timer(0.05, self.runs.start, ("x", "act")).start()
        started = time.monotonic()
        state = self.call("GET", f"/api/state?since={version}&wait=4")[1]
        self.assertGreater(state["version"], version)
        self.assertLess(time.monotonic() - started, 3)


if __name__ == "__main__":
    unittest.main()
