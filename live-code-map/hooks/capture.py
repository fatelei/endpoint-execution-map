#!/usr/bin/env python3
"""Record normalized turn and tool metadata for a connected project."""
import hashlib
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time

PROVIDERS = {"codex", "claude", "zcode", "opencode"}
PROMPT_LIMIT = 160
EDIT_TOOLS = {"edit", "multiedit", "write", "notebookedit", "apply_patch", "applypatch"}
PHASES = {"PreToolUse": "started", "PostToolUse": "returned", "PostToolUseFailure": "failed"}
LIFECYCLE = {
    "SessionStart": "session.started",
    "SessionEnd": "session.ended",
    "SessionIdle": "session.idle",
    "Stop": "turn.completed",
    "Interrupt": "turn.interrupted",
    "UserPromptSubmit": "turn.started",
    "SubagentStart": "subagent.started",
    "SubagentStop": "subagent.ended",
}


def paths_from(tool, arguments, cwd, root):
    if not isinstance(arguments, dict):
        return []
    paths = [arguments.get(key) for key in ("file_path", "filePath", "notebook_path")] if tool in EDIT_TOOLS | {"read"} else []
    if tool in {"apply_patch", "applypatch"}:
        patch = next((arguments[key] for key in ("patchText", "patch_text", "patch", "command")
                      if isinstance(arguments.get(key), str)), "")
        prefixes = ("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** Move to: ")
        for line in patch.splitlines():
            for prefix in prefixes:
                if line.startswith(prefix):
                    paths.append(line.removeprefix(prefix))
    result = []
    for path in paths:
        if not isinstance(path, str) or not 0 < len(path) <= 512:
            continue
        target = (cwd / path).resolve()
        if target.is_relative_to(root):
            relative = target.relative_to(root).as_posix()
            if relative not in result and not any(part.startswith(".") for part in Path(relative).parts):
                result.append(relative)
    return result[:8]


def normalize(provider, payload, root):
    if not isinstance(payload, dict) or not isinstance(payload.get("cwd"), str):
        return None
    cwd = Path(payload["cwd"]).resolve(strict=True)
    if not cwd.is_relative_to(root):
        return None
    event = payload.get("hook_event_name")
    identifier = payload.get("session_id")
    session = hashlib.sha256(identifier.encode()).hexdigest()[:8] if isinstance(identifier, str) else ""
    stamp = datetime.now(timezone.utc)
    record = {
        "type": "live-code-map.hook", "provider": provider, "session": session,
        "at": time.strftime("%H:%M:%S"), "timestamp": stamp.isoformat(timespec="seconds"),
    }
    native_turn = payload.get("turn_id")
    if isinstance(native_turn, str) and native_turn:
        record["turn"] = hashlib.sha256(native_turn.encode()).hexdigest()[:16]
    if event == "UserPromptSubmit":
        prompt = payload.get("prompt")
        if isinstance(prompt, str) and os.environ.get("LIVE_CODE_MAP_CAPTURE_PROMPTS") != "0":
            record["prompt"] = " ".join(prompt.split())[:PROMPT_LIMIT]
    if event in LIFECYCLE:
        return {**record, "kind": LIFECYCLE[event]}
    if event not in PHASES:
        return None
    tool = payload.get("tool_name")
    if not isinstance(tool, str):
        return None
    tool = tool.lower()
    if tool in EDIT_TOOLS:
        kind = "file_change"
    elif tool == "read":
        kind = "file_read"
    elif tool == "bash":
        kind = "command_execution"
    elif tool.startswith("mcp__"):
        kind = "mcp_tool_call"
    else:
        return None
    return {
        **record, "kind": kind, "state": PHASES[event],
        "paths": paths_from(tool, payload.get("tool_input"), cwd, root),
    }


def connection_file(root):
    key = hashlib.sha256(os.fsencode(root)).hexdigest()
    return Path.home() / ".local" / "state" / "live-code-map" / (key + ".json")


def project_state_dir(root):
    key = connection_file(root)
    return key.parent / "workspaces" / key.stem


def private_file(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError(f"Expected a private regular file at {path}")
    return fd


def auto_open_path(root, provider):
    if provider not in PROVIDERS:
        raise ValueError("Unsupported auto-open client")
    return project_state_dir(root) / ("auto-open" if provider == "codex" else f"auto-open-{provider}")


def auto_open_enabled(root, provider="codex"):
    try:
        info = auto_open_path(root, provider).lstat()
        return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
    except OSError:
        return False


def set_auto_open(root, enabled, provider="codex"):
    folder = project_state_dir(root)
    marker = auto_open_path(root, provider)
    if not enabled:
        marker.unlink(missing_ok=True)
        return
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private directory at {folder}")
    os.close(private_file(folder / "events.jsonl"))
    os.close(private_file(marker))


def project_ancestors(cwd):
    yield cwd
    if (cwd / ".git").exists():
        return
    for parent in cwd.parents:
        yield parent
        if (parent / ".git").exists():
            break


def find_uv():
    candidates = (Path.home() / ".local/bin/uv", Path("/opt/homebrew/bin/uv"), Path("/usr/local/bin/uv"))
    return shutil.which("uv") or next((str(path) for path in candidates if path.is_file() and os.access(path, os.X_OK)), None)


def start_opted_in_viewer(cwd, provider):
    root = next((path for path in project_ancestors(Path(cwd).resolve(strict=True))
                 if auto_open_enabled(path, provider)), None)
    if root is None:
        return
    uv = find_uv()
    log_path = project_state_dir(root) / "auto-open.log"
    with os.fdopen(private_file(log_path), "a") as log:
        if not uv:
            print("Live Code Map could not find uv.", file=log)
            return
        launcher = Path(__file__).resolve().parents[1] / "launch.py"
        subprocess.Popen([uv, "run", "--no-project", "--python", ">=3.10", str(launcher), str(root),
                          "--from-hook", "--client", provider],
                         cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)


def connection_at(path):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 8192:
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
        pid = record["pid"]
        log = Path(record["log"])
        if type(pid) is int and pid > 0 and log.is_absolute():
            os.kill(pid, 0)
            return log
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def find_connection(cwd, provider=None):
    root_value = os.environ.get("LIVE_CODE_MAP_ROOT")
    log_value = os.environ.get("LIVE_CODE_MAP_EVENTS")
    if root_value or log_value:
        if root_value and log_value and Path(log_value).is_absolute():
            return Path(root_value).resolve(strict=True), Path(log_value)
        return None
    cwd = Path(cwd).resolve(strict=True)
    for root in project_ancestors(cwd):
        log = connection_at(connection_file(root))
        if log:
            return root, log
        if any(auto_open_enabled(root, client) for client in ([provider] if provider else PROVIDERS)):
            return root, project_state_dir(root) / "events.jsonl"
    return None


@contextmanager
def desktop_connection(root, log):
    root = root.resolve(strict=True)
    path = connection_file(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if connection_at(path):
        raise ValueError("This project already has an active desktop viewer.")
    data = json.dumps({"pid": os.getpid(), "log": str(log.resolve(strict=True))})
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as temporary:
        temporary.write(data)
    try:
        Path(temporary.name).replace(path)
        yield
    finally:
        Path(temporary.name).unlink(missing_ok=True)
        if path.is_file() and path.read_text(encoding="utf-8") == data:
            path.unlink(missing_ok=True)


def capture(provider):
    incoming = sys.stdin.buffer.read(2_000_001)
    if len(incoming) > 2_000_000:
        return
    payload = json.loads(incoming)
    if not isinstance(payload, dict) or not isinstance(payload.get("cwd"), str):
        return
    try:
        connection = find_connection(payload["cwd"], provider)
        if connection:
            root, log = connection
            record = normalize(provider, payload, root)
            if record is not None:
                append_event(log, record)
    finally:
        if (payload.get("hook_event_name") == "SessionStart"
                and payload.get("source", "startup") in {"startup", "resume"}):
            start_opted_in_viewer(payload["cwd"], provider)


def append_event(log, record):
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode()
    flags = os.O_WRONLY | os.O_APPEND | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(log, flags)
    try:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077:
            os.write(fd, line)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 2 and sys.argv[1] in PROVIDERS:
            capture(sys.argv[1])
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
