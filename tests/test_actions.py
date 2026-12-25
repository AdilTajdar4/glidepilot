import json
import unittest

from glidepilot.actions import (
    ACTION_SCHEMA,
    ACTION_TYPES,
    VARIANT_SCHEMA,
    ActionParseError,
    parse_action,
)
from tests.support import act


class ParseTest(unittest.TestCase):
    def bad(self, raw, pattern=""):
        with self.assertRaisesRegex(ActionParseError, pattern):
            parse_action(raw)

    def test_every_action_type(self):
        point = {"target": "Button", "x": 1, "y": 2}
        samples = {
            "click": point, "double_click": point, "right_click": point, "move": point,
            "drag": {**point, "x2": 3, "y2": 4},
            "type": {"target": "Field", "text": "hi"},
            "press_key": {"target": "Field", "keys": ["enter"]},
            "hotkey": {"target": "Field", "keys": ["ctrl", "s"]},
            "scroll": {"direction": "down", "amount": 3},
            "wait": {"seconds": 2},
            "ask_user": {"text": "Which one?"},
            "done": {"text": "Finished", "success": True},
        }  # fmt: skip
        self.assertEqual(set(samples), set(ACTION_TYPES))
        for kind, fields in samples.items():
            with self.subTest(kind):
                action = parse_action(act(kind, **fields))
                self.assertEqual(action.type, kind)
                self.assertTrue(action.describe())
                # The printed form must itself be a valid action.
                self.assertEqual(parse_action(json.dumps(action.to_dict())), action)

    def test_schemas_cover_every_action(self):
        self.assertEqual(ACTION_SCHEMA["properties"]["action"]["enum"], list(ACTION_TYPES))
        names = [n for v in VARIANT_SCHEMA["anyOf"] for n in v["properties"]["action"]["enum"]]
        self.assertEqual(sorted(names), sorted(ACTION_TYPES))

    def test_tolerates_wrapping(self):
        raw = act("wait", seconds=1)
        for text in (
            f"```json\n{raw}\n```",
            f"Sure! Here it is: {raw} Hope that helps {{smile}}.",
            f"<think>maybe {act('done', text='x')}</think>{raw}",
            f"{raw}\n{raw}",
        ):
            self.assertEqual(parse_action(text).type, "wait")

    def test_rejects_ambiguous_or_missing_json(self):
        self.bad("", "no JSON")
        self.bad("I would click the button", "no JSON")
        self.bad('{"action": "click", "x": 1', "no JSON")
        self.bad('["click"]', "no JSON")
        self.bad(act("wait") + act("done", text="x"), "several actions")
        self.bad("{" * 5000, "no JSON")

    def test_rejects_bad_fields(self):
        self.bad(act("launch_missiles"), "must be one of")
        self.bad(act("click", target="B", x=1), 'both "x" and "y"')
        self.bad(act("click", target="B", x="1", y=2), "must be a number")
        self.bad(act("click", target="B", x=True, y=2), "must be a number")
        self.bad(act("click", target="B", x=1001, y=2), "between 0 and 1000")
        self.bad(act("click", target="B", x=-1, y=2), "between 0 and 1000")
        self.bad('{"action":"click","target":"B","x":NaN,"y":1}', "finite")
        self.bad('{"action":"click","target":"B","x":1' + "0" * 400 + ',"y":1}', "finite")
        self.bad(act("click", x=1, y=2), '"target"')
        self.bad(act("click", target="  ", x=1, y=2), '"target"')
        self.bad(act("drag", target="B", x=1, y=2), "x2")
        self.bad(act("type", target="F"), "non-empty")
        self.bad(act("type", target="F", text="a\x1b[0m"), "control characters")
        self.bad(act("type", target="F", text="a" * 4001), "longer")
        self.bad(act("scroll", direction="sideways"), "direction")
        self.bad(act("scroll", direction="up", amount=900), "amount")
        self.bad(act("wait", seconds=3600), "seconds")
        self.bad(act("ask_user", text=" "), "question")
        self.bad(act("done", text="x", success="yes"), "true or false")

    def test_null_means_absent(self):
        action = parse_action(act("wait", seconds=1, x=None, target=None, box=None))
        self.assertIsNone(action.x)

    def test_keys(self):
        def keys(kind, value):
            return parse_action(act(kind, target="F", keys=value)).keys

        self.assertEqual(keys("hotkey", "Ctrl+Shift+S"), ("ctrl", "shift", "s"))
        self.assertEqual(keys("hotkey", ["Control", "ESCAPE"]), ("ctrl", "esc"))
        self.assertEqual(keys("press_key", ["Return"]), ("enter",))
        self.assertEqual(keys("press_key", "+"), ("+",))
        self.assertEqual(keys("press_key", [" "]), ("space",))
        self.assertEqual(
            parse_action(act("press_key", target="F", key="Page_Down")).keys, ("pagedown",)
        )
        for kind, value in (
            ("press_key", ["a", "b"]), ("press_key", []), ("press_key", ["hyperspace"]),
            ("hotkey", ["s"]), ("hotkey", ["s", "ctrl"]), ("hotkey", ["ctrl", "ctrl"]),
            ("hotkey", [1, 2]),
        ):  # fmt: skip
            self.bad(act(kind, target="F", keys=value))

    def test_box_gives_the_point_and_bad_boxes_are_dropped(self):
        action = parse_action(act("click", target="B", box=[100, 200, 300, 400]))
        self.assertEqual((action.x, action.y), (200, 300))
        for box in ([1, 2, 3], [5, 5, 1, 1], ["a", 1, 2, 3], [0, 0, 5000, 10], "x"):
            self.assertIsNone(parse_action(act("click", target="B", x=1, y=1, box=box)).box)

    def test_pixel_answers_are_normalized(self):
        action = parse_action(
            act("click", target="B", x=1287, y=0, box=[0, 0, 1288, 728]), pixel_size=(1288, 728)
        )
        self.assertEqual((action.x, action.y), (1000, 0))
        self.assertEqual(action.box, (0, 0, 1000, 1000))
        with self.assertRaises(ActionParseError):
            parse_action(act("click", target="B", x=1400, y=0), pixel_size=(1288, 728))
