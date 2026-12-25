import threading
import time

from glidepilot.agent import GUIDE
from glidepilot.platform.base import PlatformError, WindowInfo
from glidepilot.platform.mock import MockDesktop
from glidepilot.providers.base import ProviderError
from tests.support import AgentTest, RecordingChannel, act, center

M = MockDesktop()
TEXT, SAVE, SEND = (center(r, M) for r in (M.TEXT, M.SAVE, M.SEND))


def click(target, point, **extra):
    return act("click", target=target, **point, **extra)


WRITE_NOTE = [
    click("Text area", TEXT),
    act("type", target="Text area", text="Buy milk"),
    click("Save button", SAVE),
    act("done", text="The note is saved"),
]


class ActModeTest(AgentTest):
    def test_end_to_end_task(self):
        result = self.make(WRITE_NOTE).run("Write and save a note")
        self.assertEqual(
            (result.status, result.message, result.steps), ("done", "The note is saved", 4)
        )
        self.assertTrue(result.ok)
        self.assertEqual(self.mock.saved, "Buy milk")
        self.assertEqual(self.channel.approval_steps, [])
        prompt = self.provider.exchanges[-1].prompt
        self.assertIn("Write and save a note", prompt)
        self.assertIn("1. DONE: Click Text area.", prompt)
        self.assertIn("Focused window: Notes", prompt)

    def test_end_to_end_on_a_scaled_second_monitor(self):
        desktop = MockDesktop(scale=2, origin=(-640, 200))
        result = self.make(WRITE_NOTE, desktop=desktop, max_image_side=320).run("note")
        self.assertEqual((result.status, desktop.saved), ("done", "Buy milk"))
        self.assertEqual(self.provider.exchanges[0].image.width, 320)

    def test_audit_log_records_every_step(self):
        self.make([click("Send button", SEND)], RecordingChannel([True])).run("send it")
        log = self.log()
        self.assertEqual(
            [r["event"] for r in log],
            [
                "run_started",
                "step",
                "approval_requested",
                "approval",
                "executed",
                "run_finished",
            ],
        )
        self.assertEqual(log[1]["categories"], ["message"])
        self.assertIs(log[3]["approved"], True)
        self.assertEqual({r["session"] for r in log}, {self.audit.session})

    def test_unfinished_and_failed_tasks(self):
        result = self.make([act("done", text="No such app", success=False)]).run("x")
        self.assertEqual(result.status, "failed")
        waits = [act("wait", seconds=0)] * 5
        self.assertEqual(self.make(waits, max_steps=3).run("x").status, "budget")
        self.assertEqual(len(self.provider.exchanges), 3)

    def test_repeating_the_same_step_is_stopped(self):
        result = self.make([click("Text area", TEXT)] * 20).run("x")
        self.assertEqual((result.status, result.steps), ("stuck", 6))
        self.assertNotIn("same step", self.provider.exchanges[1].prompt)
        self.assertIn("same step 2 times in a row", self.provider.exchanges[2].prompt)

    def test_repeats_are_noticed_when_coordinates_and_wording_wobble(self):
        steps = [
            act("click", target=f"Save button {n}", x=85 + n % 3, y=125 - n % 2)
            for n in range(20)
        ]
        self.assertEqual(self.make(steps).run("x").status, "stuck")
        apart = [act("click", target="Row", x=100, y=100 + 30 * n) for n in range(8)]
        self.assertEqual(self.make(apart).run("x").status, "done")

    def test_the_same_text_is_not_typed_twice_in_a_row(self):
        hello = act("type", target="Text area", text="hello")
        self.make(
            [click("Text area", TEXT), hello, hello, hello, click("Text area", TEXT), hello]
        )
        self.agent.run("x")
        self.assertEqual(self.mock.text, "hellohello")  # typing it again later is fine
        self.assertEqual(len(self.channel.named("step_discarded")), 2)
        self.assertIn("already typed", self.provider.exchanges[3].prompt)

    def test_provider_failure_ends_the_run(self):
        def fail():
            raise ProviderError("Cannot reach localhost")

        result = self.make([fail]).run("x")
        self.assertEqual((result.status, result.message), ("error", "Cannot reach localhost"))

    def test_unexpected_errors_are_reported_and_logged(self):
        def crash():
            raise ZeroDivisionError("oops")

        self.assertEqual(self.make([crash]).run("x").status, "error")
        self.assertEqual(self.log()[-1]["event"], "run_finished")

    def test_input_failures_are_told_to_the_model_then_fatal(self):
        self.make([click("Text area", TEXT), click("Save", SAVE), click("Text area", TEXT)])

        def blocked(*args):
            raise PlatformError("blocked")

        self.mock.click = blocked
        self.assertEqual(self.agent.run("x").status, "error")
        self.assertIn("FAILED", self.provider.exchanges[1].prompt)
        self.assertEqual(len(self.channel.named("step_failed")), 3)

    def test_question_and_answer(self):
        self.make([act("ask_user", text="Which name?")], RecordingChannel(answers=["s3cret"]))
        self.agent.run("x")
        self.assertIn("The owner answered: s3cret", self.provider.exchanges[1].prompt)
        self.assertNotIn("s3cret", self.audit.path.read_text("utf-8"))


class ApprovalTest(AgentTest):
    def test_nothing_happens_before_approval(self):
        def check():
            self.assertIsNone(self.mock.sent)
            self.assertNotIn("click", [e[0] for e in self.mock.events])
            return True

        self.make([click("Send button", SEND)], RecordingChannel([check])).run("x")
        self.assertIsNotNone(self.mock.sent)
        self.assertIn("Sends or publishes", self.channel.approval_steps[0].warning)

    def test_refused_step_is_not_executed(self):
        self.make([click("Send button", SEND)], RecordingChannel([False]))
        result = self.agent.run("x")
        self.assertIsNone(self.mock.sent)
        self.assertEqual(result.status, "done")  # the script went on to finish
        self.assertIn("REFUSED", self.provider.exchanges[1].prompt)

    def test_second_refusal_ends_the_run(self):
        steps = [click("Send button", SEND), click("Delete button", SAVE)]
        self.make(steps, RecordingChannel([False, False]))
        self.assertEqual(self.agent.run("x").status, "denied")
        self.assertEqual((self.mock.sent, self.mock.saved), (None, None))

    def test_each_sensitive_step_asks_again(self):
        steps = [click("Send button", SEND), click("Send button", SEND)]
        self.make(steps, RecordingChannel([True, True])).run("x")
        self.assertEqual(len(self.channel.approval_steps), 2)

    def test_click_is_dropped_when_the_screen_changed(self):
        def screen_changes():
            self.mock.background = (250, 250, 0)
            self.mock.SEND = (0, 0, 0, 0)
            return True

        self.make([click("Send button", SEND)], RecordingChannel([screen_changes])).run("x")
        self.assertNotIn("click", [e[0] for e in self.mock.events])
        self.assertIn("screen changed", self.channel.named("step_discarded")[0]["reason"])

    def test_focus_is_restored_before_keys_are_sent(self):
        def browser_takes_focus():
            self.mock.window = WindowInfo("GlidePilot - Chrome", "chrome", "9")
            return True

        self.make([act("press_key", target="file list", keys=["delete"])],
                  RecordingChannel([browser_takes_focus])).run("x")  # fmt: skip
        self.assertEqual(self.mock.activations, 1)
        self.assertEqual(self.mock.window.title, "Notes")
        self.assertIn(("key_down", "delete"), self.mock.events)

    def test_keys_are_dropped_when_focus_cannot_be_restored(self):
        def browser_takes_focus():
            self.mock.window = WindowInfo("GlidePilot - Chrome", "chrome", "9")
            return True

        self.make([act("press_key", target="file list", keys=["delete"])],
                  RecordingChannel([browser_takes_focus]))  # fmt: skip
        self.mock.activate = lambda window: False
        self.agent.run("x")
        self.assertNotIn(("key_down", "delete"), self.mock.events)

    def test_passwords_never_reach_log_history_or_ui(self):
        step = act("type", target="Password field", text="hunter2!")
        step = step.replace("because", "Type hunter2! to sign in")
        self.make([click("Text area", TEXT), step], RecordingChannel([True])).run("x")
        self.assertEqual(self.mock.text, "hunter2!")
        self.assertNotIn("hunter2", self.audit.path.read_text("utf-8"))
        self.assertNotIn(
            "hunter2", repr(self.channel.events) + repr(self.channel.approval_steps)
        )
        self.assertNotIn("hunter2", self.provider.exchanges[2].prompt)


class StopTest(AgentTest):
    def test_stop_abandons_a_hanging_model_call(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def hang():
            release.wait(10)
            return click("Send", SEND)

        self.make([hang])
        result = self.run_in_thread()
        self.wait_until(lambda: self.provider.exchanges, "the model call")
        started = time.monotonic()
        self.stop.stop()
        self.assertEqual(result().status, "stopped")
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.mock.events, [])

    def test_stop_while_waiting(self):
        self.make([act("wait", seconds=30)])
        result = self.run_in_thread()
        self.wait_until(lambda: self.channel.named("step"), "the wait step")
        self.stop.stop()
        self.assertEqual(result().status, "stopped")

    def test_mouse_takeover_during_a_run(self):
        self.make([act("wait", seconds=30)])
        result = self.run_in_thread()
        self.wait_until(lambda: self.channel.named("step"), "the wait step")
        self.mock.position = (500, 300)
        self.assertEqual(result().status, "takeover")
        self.assertEqual(self.log()[-1]["status"], "takeover")

    def test_double_escape_during_a_run(self):
        self.make([act("wait", seconds=30)])
        result = self.run_in_thread()
        self.wait_until(lambda: self.channel.named("step"), "the wait step")
        for down in (True, False, True):
            self.mock.escape = down
            time.sleep(0.06)
        self.assertEqual(result().status, "stopped")

    def test_mouse_is_free_while_approving(self):
        def move_and_approve():
            self.mock.position = (5, 300)
            time.sleep(0.08)
            return True

        self.make([click("Send button", SEND)], RecordingChannel([move_and_approve]))
        self.assertEqual(self.agent.run("x").status, "done")
        self.assertIsNotNone(self.mock.sent)

    def test_stop_during_approval_wins(self):
        def stop_then_approve():
            self.stop.stop()
            return True

        self.make([click("Send button", SEND)], RecordingChannel([stop_then_approve]))
        self.assertEqual(self.agent.run("x").status, "stopped")
        self.assertIsNone(self.mock.sent)


class GuideModeTest(AgentTest):
    def test_never_touches_the_desktop(self):
        steps = [*WRITE_NOTE[:3], click("Send button", SEND), act("hotkey", target="w", keys=["win", "r"]),
                 act("drag", target="w", x=1, y=1, x2=9, y2=9), act("scroll", direction="up"),
                 act("done", text="ok")]  # fmt: skip
        result = self.make(steps).run("x", GUIDE)
        self.assertEqual(result.status, "done")
        self.assertEqual(self.mock.events, [])
        self.assertEqual(len(self.channel.guide_steps), 7)
        self.assertIsNone(self.agent._controller)  # nothing exists that could click
        self.assertEqual(self.channel.approval_steps, [])

    def test_steps_carry_coordinates_and_warnings(self):
        self.make([click("Send button", SEND, box=[250, 50, 400, 170])]).run("x", GUIDE)
        step = self.channel.guide_steps[0]
        self.assertAlmostEqual(step.action["x"], SEND["x"], places=0)
        self.assertEqual(step.action["box"], [250, 50, 400, 170])
        self.assertIn("Sends or publishes", step.warning)
        self.assertIn("guide mode", self.provider.exchanges[0].system)

    def test_user_may_move_the_mouse(self):
        def user_does_it(step):
            self.mock.position = (90, 40)
            time.sleep(0.06)

        self.make([click("Save", SAVE)], RecordingChannel(on_guide=user_does_it))
        self.assertEqual(self.agent.run("x", GUIDE).status, "done")

    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            self.make([]).run("x", "yolo")
