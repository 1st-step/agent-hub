import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hub import discipline as policy


class Checks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_hooks_and_private_log(self):
        with policy.run(self.root, "1", "codex", "example", "private text"):
            self.assertEqual(policy.monitor(self.root)["counts"]["running"], 1)
        with self.assertRaises(ValueError):
            with policy.run(self.root, "2", "claude", "example", "Authorization: Bearer " + "x" * 40):
                self.fail("credential sent")
        with self.assertRaises(RuntimeError):
            with policy.run(self.root, "3", "test", "example", "task"):
                raise RuntimeError("private exception")
        state = policy.monitor(self.root)
        self.assertEqual([state["counts"][k] for k in ("blocked", "done", "failed")], [1, 1, 1])
        self.assertNotIn("private", json.dumps(state))
        self.assertNotIn("xxxxx", json.dumps(state))
        with self.assertRaises(ValueError):
            with policy.run(self.root, "1", "test", "example", "retry"):
                self.fail("second launch")

    def test_stalled_is_not_repeated(self):
        with policy.run(self.root, "4", "test", "example", "review"):
            with patch("hub.discipline.time.time",return_value=10**10):
                self.assertEqual(policy.monitor(self.root)["counts"]["stalled"], 1)

    def test_rules_do_not_replace_existing_instructions(self):
        d=self.root / "projects" / "Проект"
        d.mkdir(parents=True)
        (d / "AGENTS.md").write_text("existing")
        policy.apply(self.root, d.name)
        self.assertEqual((d/"AGENTS.md").read_text(), "existing")
        self.assertIn(policy.instructions(), (d/"CLAUDE.md").read_text())
        with self.assertRaises(ValueError):
            policy.apply(self.root, "..")
        with self.assertRaises(ValueError):
            policy.apply(self.root, "/")
        (d.parent / "alias").symlink_to(d)
        with self.assertRaises(ValueError):
            policy.apply(self.root, "alias")

    def test_external_hook(self):
        self.assertEqual(policy.hook(self.root, {"hook_event_name":"PreToolUse","tool_name":"Read","tool_input":{"file_path":"docs/task.md"}}),0)
        self.assertEqual(policy.hook(self.root, {"hook_event_name":"PreToolUse","tool_name":"Read","tool_input":{"file_path":".env"}}),2)
        self.assertEqual(policy.hook(self.root, {"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"echo 1"}}),2)
        self.assertEqual(policy.hook(self.root, {"hook_event_name":"PostToolUse","tool_name":"Read"}),0)
        self.assertEqual(policy.monitor(self.root)["counts"]["blocked"],2)
