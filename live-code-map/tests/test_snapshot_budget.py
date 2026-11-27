import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from live import Workspace


class SnapshotBudgetTest(unittest.TestCase):
    def test_new_file_diff_when_baseline_is_full(self):
        budget = 96
        with tempfile.TemporaryDirectory() as directory, patch("live.BASELINE_BUDGET", budget):
            root = Path(directory)
            history = root / ".history.json"
            (root / "existing.py").write_bytes(b"#" + b"a" * 94 + b"\n")
            workspace = Workspace(root, history=history)
            self.assertEqual(workspace.baseline_size, budget)

            new_file = root / "new_file.py"
            new_file.write_text("def double(value):\n    return value\n", encoding="utf-8")
            workspace.scan()
            self.assertIn("+    return value", workspace.change(new_file.name)["lines"])

            new_file.write_text("def double(value):\n    return value * 2\n", encoding="utf-8")
            workspace.scan()
            diff = workspace.change(new_file.name)
            self.assertIn("-    return value", diff["lines"])
            self.assertIn("+    return value * 2", diff["lines"])
            self.assertLessEqual(workspace.baseline_size, budget)
            self.assertEqual(Workspace(root, history=history).change(new_file.name), diff)
