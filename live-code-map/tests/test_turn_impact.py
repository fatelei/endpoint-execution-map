import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hooks.capture import normalize
from live import Workspace


class TurnImpactTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def write(self, path, code):
        (self.root / path).write_text(code, encoding="utf-8")

    def hook(self, workspace, kind, *, session="ab12cd34", **fields):
        workspace.decode_event({
            "type": "live-code-map.hook", "provider": "codex", "session": session,
            "kind": kind, "timestamp": "2026-11-30T10:00:00+00:00", **fields,
        })

    def test_prompt_is_bounded_and_only_normalized_fields_are_recorded(self):
        event = normalize("codex", {
            "hook_event_name": "UserPromptSubmit", "cwd": str(self.root),
            "session_id": "session-secret", "turn_id": "turn-secret",
            "prompt": "Change\n the order " + "x" * 300, "transcript_path": "/private/chat.json",
        }, self.root)
        self.assertEqual(event["kind"], "turn.started")
        self.assertTrue(event["prompt"].startswith("Change the order "))
        self.assertLessEqual(len(event["prompt"]), 160)
        self.assertNotIn("transcript_path", event)
        self.assertNotEqual(event["turn"], "turn-secret")

    def test_capture_can_disable_the_prompt_without_disabling_turns(self):
        with patch.dict("os.environ", {"LIVE_CODE_MAP_CAPTURE_PROMPTS": "0"}):
            for client in ("codex", "claude", "zcode", "opencode"):
                with self.subTest(client=client):
                    event = normalize(client, {"cwd": str(self.root), "hook_event_name": "UserPromptSubmit",
                                               "prompt": "keep private"}, self.root)
                    self.assertEqual(event["kind"], "turn.started")
                    self.assertNotIn("prompt", event)

    def test_removed_function_keeps_previous_call_sites_and_graph_step(self):
        self.write("storage.py", "def save():\n    return 1\n")
        self.write("http.py", "from storage import save\ndef post():\n    return save()\n")
        directory = self.root / ".live-code-map"
        directory.mkdir()
        (directory / "graph.json").write_text("""{
            "title":"POST /orders", "nodes":[
                {"id":"a","label":"Persist","source":[{"path":"storage.py","line":1}]},
                {"id":"b","label":"Handle","source":[{"path":"http.py","line":3}]}
            ], "scenarios":[{"label":"Order","steps":["b","a","b"]}]
        }""")
        workspace = Workspace(self.root)
        self.assertEqual(workspace.snapshot()["executionMap"]["chains"][0]["title"], "POST /orders")
        self.assertEqual(workspace.execution_chain(0, "")["steps"][0]["impact"], "")
        self.hook(workspace, "turn.started")
        self.hook(workspace, "command_execution", state="started")
        (self.root / "storage.py").unlink()
        self.hook(workspace, "turn.completed")
        report = workspace.turn_report(workspace.turn_summaries()[0]["id"])
        self.assertTrue(report["symbols"][0]["removed"])
        self.assertEqual(report["callers"][0]["symbol"], "post")
        self.assertEqual([step["impact"] for step in report["endpoints"][0]["steps"]],
                         ["upstream", "direct", "upstream"])

    def test_concurrent_sessions_preserve_explicit_note_and_edit_ownership(self):
        for name in ("one.py", "two.py"):
            self.write(name, "value = 1\n")
        workspace = Workspace(self.root)
        self.hook(workspace, "turn.started", prompt="One")
        self.hook(workspace, "turn.started", session="cd34ab12", prompt="Two")
        workspace.decode_event({"type": "live-code-map.design", "provider": "codex", "session": "cd34ab12",
                                "decision": "Two only", "reason": "test", "flow": "same"})
        for index, (name, session) in enumerate((("one.py", "ab12cd34"), ("two.py", "cd34ab12")), 2):
            self.hook(workspace, "file_change", session=session, state="started", paths=[name])
            self.write(name, f"value = {index}\n")
        self.hook(workspace, "turn.completed")
        self.hook(workspace, "turn.completed", session="cd34ab12")
        reports = {row["prompt"]: workspace.turn_report(row["id"]) for row in workspace.turn_summaries()}
        self.assertEqual(list(reports["One"]["diffs"]), ["one.py"])
        self.assertEqual(list(reports["Two"]["diffs"]), ["two.py"])
        self.assertEqual(reports["One"]["notes"], [])
        self.assertEqual(reports["Two"]["notes"][0]["decision"], "Two only")

    def test_turns_keep_separate_notes_diffs_and_upstream_endpoint_steps(self):
        self.write("storage.py", "def save():\n    return 1\n\ndef untouched():\n    pass\n")
        self.write("service.py", "from storage import save\ndef orders():\n    return save()\n")
        self.write("http.py", "from service import orders\ndef post():\n    return orders()\n")
        self.write("architecture.json", """{"modules":[{"id":"orders","title":"Orders","chains":[
          {"title":"POST /orders","steps":[
            {"title":"Handle","source":{"path":"http.py","line":2}},
            {"title":"Persist","source":{"path":"storage.py","line":1}},
            {"title":"Unrelated","source":{"path":"storage.py","line":4}}
          ]}
        ]}]}""")
        history = self.root / ".history.json"
        options = {"history": history, "execution_map": self.root / "architecture.json"}
        workspace = Workspace(self.root, **options)
        self.hook(workspace, "turn.started", prompt="Change storage")
        self.hook(workspace, "file_change", state="started", paths=["storage.py"])
        workspace.decode_event({"type":"live-code-map.design", "decision":"Use 2", "reason":"test", "flow":"same"})
        self.write("storage.py", "\ndef save():\n    return 2\n\ndef untouched():\n    pass\n")
        self.hook(workspace, "turn.completed")
        first = workspace.turn_summaries()[0]["id"]

        self.hook(workspace, "turn.started", prompt="Remove the call")
        self.hook(workspace, "file_change", state="started", paths=["service.py"])
        self.write("service.py", "from storage import save\ndef orders():\n    return 0\n")
        self.hook(workspace, "turn.completed")
        second = workspace.turn_summaries()[0]["id"]
        self.assertNotEqual(first, second)
        self.assertEqual(workspace.snapshot()["sessions"][0]["session"], "ab12cd34")
        self.assertEqual(workspace.call_index.upstream([("storage.py", "save")]), [])
        report = Workspace(self.root, **options).turn_report(first)
        self.assertEqual(report["prompt"], "Change storage")
        self.assertEqual(report["events"][0]["kind"], "turn.started")
        self.assertEqual(report["notes"][0]["decision"], "Use 2")
        self.assertIn("+    return 2", report["diffs"]["storage.py"]["lines"])
        self.assertEqual([row["symbol"] for row in report["symbols"]], ["save"])
        self.assertEqual([row["symbol"] for row in report["callers"]], ["orders", "post"])
        steps = report["endpoints"][0]["steps"]
        self.assertEqual([(step["number"], step["impact"]) for step in steps],
                         [(1, "upstream"), (2, "direct"), (3, "")])
