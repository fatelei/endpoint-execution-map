"""Bounded on-disk history for a local workspace."""
import base64
import binascii
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile


MAX_SNAPSHOT = 128_000
MAX_CHANGES = 32
MAX_HISTORY_BYTES = 12_000_000
WORKSPACE_EVENTS = {"added", "modified", "removed"}


def write_json(path, value):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def project_path(value):
    if not isinstance(value, str) or not value or len(value) > 2048:
        return False
    parts = value.split("/")
    return all(part and part not in {".", ".."} for part in parts)


def save_history(path, workspace):
    changes = [[name, *[base64.b64encode(value).decode("ascii") if value is not None else None
                       for value in pair]] for name, pair in workspace.changes.items()]
    events = [{"path": event["path"], "kind": event["kind"], "time": event["time"]}
              for event in reversed(workspace.activity) if event["source"] == "workspace"]
    write_json(path, {"root": str(workspace.root), "changes": changes, "events": events})


def load_history(path, workspace):
    try:
        if path.stat().st_size > MAX_HISTORY_BYTES:
            raise ValueError("History file exceeded its size limit")
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or saved.get("root") != str(workspace.root):
            raise ValueError("History belongs to a different project")
        for row in saved["changes"][-MAX_CHANGES:]:
            name, left, right = row
            if project_path(name):
                pair = [base64.b64decode(value, validate=True) if value is not None else None for value in (left, right)]
                if all(value is None or len(value) <= MAX_SNAPSHOT for value in pair):
                    workspace.remember_change(name, *pair)
        for event in saved["events"][-48:]:
            name, kind, at = event.get("path"), event.get("kind"), event.get("time")
            if project_path(name) and kind in WORKSPACE_EVENTS and isinstance(at, str) and len(at) == 8:
                workspace.event("workspace", kind, name, at=at)
    except FileNotFoundError:
        return
    except (OSError, ValueError, TypeError, AttributeError, KeyError, binascii.Error) as error:
        print(f"Cannot read saved history: {error}", file=sys.stderr)
