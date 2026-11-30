import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from live import SNAPSHOT_LIMIT, Workspace


class TurnDiffTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.file = self.root / "example.py"
        self.file.write_text("def f():\n    return 1\n")

    def hook(self, workspace, kind, state="", session="1234abcd"):
        workspace.decode_event({
            "type": "live-code-map.hook", "provider": "codex",
            "session": session, "kind": kind, "state": state,
            "paths": [self.file.name] if kind == "file_change" else [],
        })

    def test_turn_accumulates_saves_and_freezes_at_matching_stop(self):
        history = self.root / ".history.json"
        workspace = Workspace(self.root, history=history)
        self.hook(workspace, "file_change", "started")
        self.file.write_text("def f():\n    return 2\n")
        workspace.scan()
        self.hook(workspace, "turn.completed", session="abcd1234")

        self.hook(workspace, "file_change", "started")
        self.file.write_text("def f():\n    g()\n    return 2\n")
        self.hook(workspace, "turn.completed")

        turn = workspace.change(self.file.name, "turn")
        self.assertIn("-    return 1", turn["lines"])
        self.assertIn("+    return 2", turn["lines"])
        self.assertIn("+    g()", turn["lines"])
        self.assertNotIn("-    return 1", workspace.change(self.file.name)["lines"])
        inspected = workspace.inspect(self.file.name, "f")
        self.assertEqual(inspected["turnChange"], turn)
        self.assertEqual(inspected["change"], workspace.change(self.file.name))
        self.assertEqual(Workspace(self.root, history=history).change(self.file.name, "turn"), turn)

        self.hook(workspace, "file_change", "started")
        self.file.write_text("def f():\n    g()\n    return 3\n")
        self.hook(workspace, "turn.completed")
        self.assertIn("-    return 2", workspace.change(self.file.name, "turn")["lines"])

    def git(self, *args):
        subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True)

    def test_polling_uses_new_hook_events_for_turn_boundaries(self):
        events = self.root / ".events.jsonl"

        def append(kind, state="", session="1234abcd"):
            record = {
                "type": "live-code-map.hook", "provider": "codex", "kind": kind,
                "state": state, "session": session,
                "paths": [self.file.name] if kind == "file_change" else [],
            }
            with events.open("a") as stream:
                stream.write(json.dumps(record) + "\n")

        append("file_change", "started", "abcd1234")
        workspace = Workspace(self.root, events=events)
        append("file_change", "started")
        self.file.write_text("def f():\n    return 2\n")
        append("turn.completed")
        workspace.refresh()
        self.assertIn("-    return 1", workspace.change(self.file.name, "turn")["lines"])

        self.file.write_text("def f():\n    return 3\n")
        workspace.scan()
        self.assertIsNone(workspace.change(self.file.name, "turn"))

    def test_git_fallback_handles_budget_miss_large_file_and_deletion(self):
        large = self.root / "large.py"
        large.write_text("#" + "x" * SNAPSHOT_LIMIT + "\nvalue = 1\n")
        self.git("init")
        self.git("add", self.file.name, large.name)
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", "commit", "-m", "base")
        with patch("live.BASELINE_BUDGET", 0):
            workspace = Workspace(self.root)
            self.file.write_text("def f():\n    return 2\n")
            large.write_text("#" + "x" * SNAPSHOT_LIMIT + "\nvalue = 2\n")
            workspace.scan()
            self.assertIn("-    return 1", workspace.change(self.file.name)["lines"])
            self.assertIn("+value = 2", workspace.change(large.name)["lines"])
            large.unlink()
            workspace.scan()
            self.assertIn("-value = 2", workspace.change(large.name)["lines"])
