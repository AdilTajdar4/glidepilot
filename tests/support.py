"""Shared helpers. Everything here is stdlib only."""

import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from glidepilot.agent import Agent
from glidepilot.audit import AuditLog
from glidepilot.config import Config
from glidepilot.platform.base import EncodedImage
from glidepilot.platform.mock import MockDesktop
from glidepilot.providers.base import VisionProvider
from glidepilot.safety import StopController

IMAGE = EncodedImage(b"\xff\xd8image", "image/jpeg", 1000, 500)


def center(rect, desktop):
    """Normalized center of a mock-desktop rectangle."""
    left, top, right, bottom = rect
    return {
        "x": round((left + right) / 2 / (desktop.region.width - 1) * 1000, 2),
        "y": round((top + bottom) / 2 / (desktop.region.height - 1) * 1000, 2),
    }


def act(action, **fields):
    return json.dumps({"reason": "because", "action": action, **fields})


class IsolatedTest(unittest.TestCase):
    """Runs with an empty home directory and no provider keys from the real environment."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = folder.name
        clean = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("GLIDEPILOT_") and not k.endswith("_API_KEY")
        }
        clean["GLIDEPILOT_HOME"] = self.home
        patch = mock.patch.dict(os.environ, clean, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def wait_until(self, condition, message="condition", timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.005)
        self.fail(f"timed out waiting for {message}")


class ScriptedProvider(VisionProvider):
    """Returns prepared replies through the real parsing and correction code.

    An entry may also be a callable, which runs first and returns the reply.
    """

    name = "scripted"

    def __init__(self, replies, **options):
        super().__init__("script-1", "http://localhost:1", **options)
        self.replies = list(replies)
        self.exchanges = []

    def complete(self, exchange):
        self.exchanges.append(exchange)
        reply = self.replies.pop(0) if self.replies else act("done", text="out of script")
        return reply() if callable(reply) else reply

    def check(self):
        return "ready"


class RecordingChannel:
    def __init__(self, approvals=(), answers=(), on_guide=None):
        self.approvals = list(approvals)
        self.answers = list(answers)
        self.on_guide = on_guide
        self.approval_steps = []
        self.guide_steps = []
        self.events = []

    def approve(self, step):
        self.approval_steps.append(step)
        value = self.approvals.pop(0)
        return value() if callable(value) else value

    def ask(self, question):
        return self.answers.pop(0)

    def guide(self, step):
        self.guide_steps.append(step)
        if self.on_guide:
            self.on_guide(step)

    def emit(self, event, data):
        self.events.append((event, data))

    def named(self, name):
        return [data for event, data in self.events if event == name]


class AgentTest(IsolatedTest):
    def make(self, replies, channel=None, desktop=None, **settings):
        self.mock = desktop or MockDesktop()
        self.channel = channel or RecordingChannel()
        self.provider = ScriptedProvider(replies)
        self.stop = StopController()
        self.audit = AuditLog()
        self.addCleanup(self.audit.close)
        options = {"start_delay": 0, "settle_delay": 0, "overlay": False, **settings}
        self.agent = Agent(
            self.mock.desktop(),
            self.provider,
            self.channel,
            Config(**options),
            self.stop,
            self.audit,
        )
        return self.agent

    def run_in_thread(self, task="task", mode="act"):
        box = []
        thread = threading.Thread(
            target=lambda: box.append(self.agent.run(task, mode)), daemon=True
        )
        thread.start()

        def result():
            thread.join(5)
            self.assertTrue(box, "the run did not finish")
            return box[0]

        return result

    def log(self):
        return [json.loads(line) for line in self.audit.path.read_text("utf-8").splitlines()]
