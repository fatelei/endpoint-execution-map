#!/usr/bin/env python3
"""Local-only prototype for watching and inspecting Python source."""
import argparse
import ast
from collections import Counter, deque
from contextlib import nullcontext
from difflib import unified_diff
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
from threading import Event, Lock, Thread
import time
import tokenize
from urllib.parse import parse_qs, urlsplit

from hooks.capture import PROVIDERS, auto_open_enabled, desktop_connection, set_auto_open
from history import MAX_CHANGES, MAX_SNAPSHOT, load_history, save_history, write_json

SKIP = {".git", ".venv", ".agents", ".codex", "venv", "__pycache__", "node_modules", "build", "dist"}
DEFINITION = (ast.FunctionDef, ast.AsyncFunctionDef)
MAX_FILE_SIZE = 768_000
SNAPSHOT_LIMIT = MAX_SNAPSHOT
BASELINE_BUDGET = 24_000_000
TEXT_SUFFIXES = {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt",
                 ".rb", ".php", ".c", ".h", ".cpp", ".hpp", ".swift", ".vue", ".svelte", ".sql",
                 ".css", ".html", ".md"}
HOOK_KINDS = {"session.started", "session.ended", "session.idle", "turn.completed", "subagent.started",
              "subagent.ended", "file_change", "file_read", "command_execution", "mcp_tool_call"}


def body_nodes(body):
    pending = list(reversed(body))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, (*DEFINITION, ast.ClassDef, ast.Lambda)):
            pending.extend(reversed(list(ast.iter_child_nodes(node))))


def name_of(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = name_of(node.value)
        return parent + "." + node.attr if parent else ""
    return ""


def module_name(path):
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def module_group(path):
    parts = path.split("/")
    if len(parts) >= 3 and parts[-1].endswith(".py"):
        return "/".join(parts[:2])
    return parts[0] if len(parts) > 1 else "."


def import_specs(path, tree):
    name = module_name(path).split(".")
    package = name if path.endswith("/__init__.py") else name[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield (alias.name,), node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level > len(package):
                continue
            prefix = package[:len(package) - node.level + 1] if node.level else []
            base = ".".join([*prefix, *([node.module] if node.module else [])])
            for alias in node.names:
                if base:
                    yield (f"{base}.{alias.name}", base), node.lineno


def import_names(nodes, path):
    result = {}
    package = module_name(path).split(".")
    if not path.endswith("/__init__.py"):
        package = package[:-1]
    for node in nodes:
        if isinstance(node, ast.Import):
            for item in node.names:
                bound = item.asname or item.name.split(".")[0]
                result[bound] = item.name if item.asname else bound
        elif isinstance(node, ast.ImportFrom):
            if node.level > len(package) + 1:
                continue
            parent = ".".join(package[:len(package) - node.level + 1]) if node.level else ""
            origin = ".".join(part for part in [parent, node.module] if part)
            for item in node.names:
                if item.name != "*":
                    result[item.asname or item.name] = ".".join(part for part in [origin, item.name] if part)
    return result


def parse(path, file):
    with tokenize.open(file) as stream:
        return parse_text(path, stream.read())


def summarize_flow(body, source):
    remaining = 80
    flow_end = (ast.Return, ast.Raise, ast.Break, ast.Continue)
    loops = (ast.For, ast.AsyncFor, ast.While)

    def stops(steps):
        if not steps:
            return False
        last = steps[-1]
        return last["kind"] in {"return", "raise", "break", "continue"} or (
            last["kind"] == "condition" and all(stops(branch["steps"]) for branch in last["branches"]))

    def block(statements, depth=0):
        nonlocal remaining
        steps = []
        for statement in statements:
            if remaining == 0 or depth == 5:
                steps.append({"kind": "omitted"})
                break
            remaining -= 1
            kind = "statement"
            branches = []
            if isinstance(statement, ast.If):
                kind = "condition"
                branches = [("branchTrue", statement.body), ("branchFalse", statement.orelse)]
            elif isinstance(statement, loops):
                kind = "loop"
                branches = [("branchBody", statement.body)]
                if statement.orelse:
                    branches.append(("branchComplete", statement.orelse))
            elif isinstance(statement, flow_end):
                kind = type(statement).__name__.lower()
            elif isinstance(statement, (ast.Try, ast.With, ast.AsyncWith, ast.Match)) or (
                    hasattr(ast, "TryStar") and isinstance(statement, ast.TryStar)):
                kind = "compound"
            text = source[statement.lineno - 1].encode()
            end = statement.end_col_offset if statement.end_lineno == statement.lineno else None
            label = text[statement.col_offset:end].decode().rstrip()
            steps.append({"kind": kind, "label": label[:140], "line": statement.lineno,
                          "branches": [{"label": title, "steps": block(nodes, depth + 1)}
                                       for title, nodes in branches]})
            if stops(steps):
                break
        return steps

    return block(body)


def parse_text(path, code):
    tree = ast.parse(code)
    imports = import_names(body_nodes(tree.body), path)
    symbols = {}

    def collect(body, prefix="", class_name=""):
        for node in body_nodes(body):
            if isinstance(node, ast.ClassDef):
                qualified = prefix + node.name
                collect(node.body, qualified + ".", qualified)
            elif isinstance(node, DEFINITION):
                qualified = prefix + node.name
                children = list(body_nodes(node.body))
                call_nodes = sorted((child for child in children if isinstance(child, ast.Call)),
                                    key=lambda child: (child.lineno, child.col_offset))
                calls = [(name_of(child.func), child.lineno) for child in call_nodes]
                symbols[qualified] = {
                    "name": qualified, "line": node.lineno, "class": class_name, "calls": calls,
                    "imports": imports | import_names(children, path), "body": node.body,
                }
                collect(node.body, qualified + ".", class_name)

    collect(tree.body)
    return code.splitlines(), symbols


class Workspace:
    def __init__(self, root, events=None, history=None):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Project must be a directory")
        self.events = events
        self.history = history
        self.files = {}
        self.modules = {}
        self.dependency_sources = {}
        self.dependency_index = None
        self.cache = {}
        self.failures = {}
        self.baseline = {}
        self.baseline_size = 0
        self.changes = {}
        self.activity = deque(maxlen=48)
        self.design = None
        self.sequence = 0
        self.revision = 0
        self.last_scan = 0.0
        self.offset = 0
        self.log_identity = None
        self.scan()
        if self.history:
            load_history(self.history, self)

    def event(self, source, kind, path="", state="", provider="", session="", at=""):
        self.sequence += 1
        self.activity.appendleft({
            "id": self.sequence, "source": source, "kind": kind, "path": path, "state": state,
            "provider": provider, "session": session, "time": at or time.strftime("%H:%M:%S"),
        })

    def scan(self):
        wanted = {}
        modules = {}
        for parent, names, files in os.walk(self.root, followlinks=False):
            names[:] = [n for n in names if n not in SKIP and not n.startswith(".")]
            for name in files:
                if Path(name).suffix.lower() not in TEXT_SUFFIXES or name.startswith("."):
                    continue
                item = Path(parent) / name
                try:
                    if item.is_symlink():
                        continue
                    info = item.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_SIZE:
                    continue
                path = item.relative_to(self.root).as_posix()
                wanted[path] = (info.st_mtime_ns, info.st_size, info.st_ino)
                if path.endswith(".py"):
                    mod = module_name(path)
                    for key in {mod, mod.removeprefix("src.")}:
                        modules.setdefault(key, []).append(path)
        changed = {path for path in wanted if self.files.get(path) != wanted[path]}
        removed = self.files.keys() - wanted.keys()
        initialized = bool(self.last_scan)
        previous_files = self.files
        self.files = wanted
        self.modules = modules
        for path in sorted(removed):
            self.dependency_sources.pop(path, None)
            before = self.baseline.pop(path, None)
            if before is not None:
                self.baseline_size -= len(before)
            if initialized:
                self.remember_change(path, before, b"")
        if initialized and (changed or removed):
            self.revision += 1
            for path in sorted(changed):
                self.event("workspace", "modified" if path in previous_files else "added", path)
            for path in sorted(removed):
                self.event("workspace", "removed", path)
                self.cache.pop(path, None)
                self.failures.pop(path, None)
        for path in sorted(changed):
            before = self.baseline.pop(path, None)
            if before is not None:
                self.baseline_size -= len(before)
            needed = wanted[path][1]
            if initialized and needed <= min(SNAPSHOT_LIMIT, BASELINE_BUDGET):
                while self.baseline_size + needed > BASELINE_BUDGET:
                    oldest_path = next(iter(self.baseline))
                    self.baseline_size -= len(self.baseline.pop(oldest_path))
            capacity = min(SNAPSHOT_LIMIT, BASELINE_BUDGET - self.baseline_size)
            if needed <= capacity:
                try:
                    with self.safe_path(path).open("rb") as stream:
                        content = stream.read(capacity + 1)
                    if len(content) <= capacity and b"\x00" not in content:
                        self.baseline[path] = content
                        self.baseline_size += len(content)
                except (OSError, ValueError):
                    pass
            if initialized:
                previous = before if path in previous_files else b""
                self.remember_change(path, previous, self.baseline.get(path))
        self.last_scan = time.monotonic()
        if self.history and initialized and (changed or removed):
            try:
                save_history(self.history, self)
            except OSError as error:
                print(f"Cannot save history: {error}", file=sys.stderr)

    def architecture(self):
        if self.dependency_index and self.dependency_index[0] == self.revision:
            return self.dependency_index[1:]
        groups = {}
        file_dependencies = {}
        edges = {}
        parsed = 0
        skipped = 0
        for path, version in sorted(self.files.items()):
            group = module_group(path)
            groups.setdefault(group, []).append(path)
            if not path.endswith(".py"):
                continue
            cached = self.dependency_sources.get(path)
            if cached is None or cached[0] != version:
                try:
                    with tokenize.open(self.safe_path(path)) as stream:
                        specs = list(import_specs(path, ast.parse(stream.read())))
                except (OSError, SyntaxError, UnicodeError, ValueError, RecursionError):
                    specs = None
                cached = self.dependency_sources[path] = (version, specs)
            specs = cached[1]
            if specs is None:
                skipped += 1
                continue
            parsed += 1
            dependencies = set()
            for names, line in specs:
                for name in names:
                    candidates = self.modules.get(name, [])
                    if len(candidates) == 1:
                        target = candidates[0]
                        if target != path:
                            dependencies.add((target, line))
                        break
            file_dependencies[path] = [
                {"path": target, "line": line} for target, line in sorted(dependencies, key=lambda row: (row[1], row[0]))
            ]
            for target, line in sorted(dependencies, key=lambda row: (row[1], row[0])):
                destination = module_group(target)
                if group != destination:
                    edge = edges.setdefault((group, destination), {"source": group, "target": destination,
                                                                  "count": 0, "example": {"path": path, "line": line, "target": target}})
                    edge["count"] += 1
        graph = {"modules": [{"name": name, "count": len(files)} for name, files in sorted(groups.items())],
                 "edges": sorted(edges.values(), key=lambda edge: (-edge["count"], edge["source"], edge["target"])),
                 "parsed": parsed, "skipped": skipped, "files": len(self.files), "revision": self.revision}
        self.dependency_index = (self.revision, graph, groups, file_dependencies)
        return graph, groups, file_dependencies

    def architecture_module(self, name):
        graph, groups, _ = self.architecture()
        if name not in groups:
            raise ValueError("Module no longer exists")
        return {"name": name, "files": groups[name],
                "changed": [path for path in groups[name] if path in self.changes],
                "edges": [edge for edge in graph["edges"] if name in (edge["source"], edge["target"])]}

    def remember_change(self, path, before, after):
        self.changes.pop(path, None)
        self.changes[path] = (before, after)
        if len(self.changes) > MAX_CHANGES:
            del self.changes[next(iter(self.changes))]

    def change(self, path):
        if path not in self.changes:
            return None
        before, after = self.changes[path]
        if before is None or after is None:
            return {"issue": "missingSnapshots", "lines": [], "truncated": False}
        try:
            rows = list(unified_diff(before.decode().splitlines(), after.decode().splitlines(), n=2, lineterm=""))
        except UnicodeError:
            return {"issue": "utf8Diff", "lines": [], "truncated": False}
        return {"issue": "", "lines": rows[2:222], "truncated": len(rows) > 222}

    def safe_path(self, path):
        if path not in self.files:
            raise ValueError("Source is not in the project index")
        file = (self.root / path).resolve(strict=True)
        if not file.is_relative_to(self.root) or not file.is_file() or file.stat().st_size > MAX_FILE_SIZE:
            raise ValueError("Source is outside the project index")
        return file

    def read(self, path):
        version = self.files.get(path)
        if version is None:
            raise ValueError("File is not in the project index")
        cached = self.cache.get(path)
        if cached is not None and cached[0] == version:
            return cached[1], cached[2], ""
        if self.failures.get(path, (None,))[0] != version:
            try:
                file = self.safe_path(path)
                if path.endswith(".py"):
                    lines, symbols = parse(path, file)
                else:
                    lines, symbols = file.read_text(encoding="utf-8").splitlines(), {}
            except (OSError, SyntaxError, UnicodeError, RecursionError, ValueError) as error:
                self.failures[path] = (version, f"{type(error).__name__}: cannot parse this revision")
            else:
                self.cache[path] = (version, lines, symbols)
                self.failures.pop(path, None)
                return lines, symbols, ""
        return (*(cached[1:] if cached else ([], {})), self.failures[path][1])

    def resolve(self, path, symbol, expression, local):
        parts = expression.split(".")
        if parts[0] in {"self", "cls"} and len(parts) == 2 and symbol["class"]:
            candidate = symbol["class"] + "." + parts[1]
            if candidate in local:
                return path, candidate, local[candidate]
        if len(parts) == 1:
            scope = symbol["name"].split(".")[:-1]
            while scope:
                candidate = ".".join([*scope, expression])
                if candidate in local:
                    return path, candidate, local[candidate]
                scope.pop()
            if expression in local:
                return path, expression, local[expression]
        if parts[0] not in symbol["imports"]:
            return None
        qualified = [*symbol["imports"][parts[0]].split("."), *parts[1:]]
        for index in range(len(qualified) - 1, 0, -1):
            paths = self.modules.get(".".join(qualified[:index]), [])
            if len(paths) != 1:
                continue
            candidate = ".".join(qualified[index:])
            _, found, issue = self.read(paths[0])
            if candidate in found and not issue:
                return paths[0], candidate, found[candidate]
        return None

    def inspect(self, path, name, focus=None):
        lines, symbols, issue = self.read(path)
        name = name or next(iter(symbols), "")
        if name and name not in symbols:
            raise ValueError("Symbol moved or was removed. Select a function again.")
        item = symbols.get(name)
        line = item["line"] if item else 1
        focus = focus if focus is not None and 1 <= focus <= len(lines) else line
        start = max(0, focus - 3)
        calls = []
        if item:
            for expression, call_line in item["calls"][:120]:
                target = self.resolve(path, item, expression, symbols) if expression and not issue else None
                calls.append({
                    "label": expression or "Call through a computed expression", "line": call_line,
                    "target": {"path": target[0], "symbol": target[1], "line": target[2]["line"]} if target and not issue else None,
                })
        changed_calls = None
        before, _ = self.changes.get(path, (None, None))
        _, after = self.changes.get(path, (None, None))
        if item and before is not None and not issue and after == self.baseline.get(path):
            try:
                _, before_symbols = parse_text(path, before.decode())
            except (SyntaxError, UnicodeError, RecursionError):
                pass
            else:
                previous = Counter(call for call, _ in before_symbols.get(name, {}).get("calls", []) if call)
                current = Counter(call for call, _ in item["calls"] if call)
                changed_calls = {"added": sorted((current - previous).elements())[:20],
                                 "removed": sorted((previous - current).elements())[:20]}
        related = {}
        for call in calls:
            target = call["target"]
            if target:
                key = (target["path"], target["symbol"])
                if key not in related:
                    related[key] = {**target, "sites": [], "labels": []}
                card = related[key]
                if call["line"] not in card["sites"]:
                    card["sites"].append(call["line"])
                if call["label"] not in card["labels"]:
                    card["labels"].append(call["label"])
        cards = list(related.values())[:12]
        for card in cards:
            source, _, _ = self.read(card["path"])
            offset = card["line"] - 1
            card["preview"] = [row[:240] for row in source[offset:offset + 4]]
        return {
            "path": path, "symbol": name, "line": line, "focus": focus, "issue": issue,
            "symbols": list(symbols), "calls": calls,
            "callsTruncated": bool(item and len(item["calls"]) > 120),
            "flow": summarize_flow(item["body"], lines) if item and not issue else None,
            "preview": [{"line": i + 1, "text": lines[i]} for i in range(start, min(len(lines), focus + 15))],
            "canvasPreview": [row[:240] for row in lines[line - 1:line + 4]],
            "cards": cards, "moreCards": len(related) - len(cards),
            "module": module_group(path),
            "change": self.change(path), "callChanges": changed_calls, "python": path.endswith(".py"),
        }

    def poll_events(self):
        if self.events is None:
            return
        try:
            with self.events.open("rb") as stream:
                stats = os.fstat(stream.fileno())
                identity = (stats.st_dev, stats.st_ino)
                if identity != self.log_identity or stats.st_size < self.offset:
                    self.offset = 0
                    self.log_identity = identity
                stream.seek(self.offset)
                # Read bounded batches. Leave a partial, currently written line for the next poll.
                batch = stream.read(2_000_000)
                end = batch.rfind(b"\n")
                if end < 0:
                    if len(batch) == 2_000_000:
                        self.offset += len(batch)
                    return
                self.offset += end + 1
        except OSError:
            return
        for line in batch[:end].splitlines():
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    self.decode_event(event)
            except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
                continue

    def decode_event(self, event):
        phase = event.get("type")
        if phase == "live-code-map.design":
            note = {key: event.get(key) for key in ("decision", "reason", "flow")}
            if all(isinstance(value, str) and 0 < len(value) <= 400 for value in note.values()):
                self.design = note
                self.event("agent", "design")
            return
        if phase == "live-code-map.hook":
            provider, kind = event.get("provider"), event.get("kind")
            if provider not in PROVIDERS or kind not in HOOK_KINDS:
                return
            status = event.get("state", "")
            if status not in {"", "started", "returned", "failed"}:
                return
            session = event.get("session", "")
            session = session if isinstance(session, str) and len(session) == 8 and all(c in "0123456789abcdef" for c in session) else ""
            at = event.get("at", "")
            at = at if isinstance(at, str) and len(at) == 8 and all(c in "0123456789:" for c in at) else ""
            paths = event.get("paths") or [""]
            if isinstance(paths, list):
                for path in paths[:8]:
                    if isinstance(path, str) and len(path) <= 512 and (self.root / path).resolve().is_relative_to(self.root):
                        self.event("agent", kind, path, status, provider, session, at)
            return
        if phase in {"turn.started", "turn.completed", "turn.failed"}:
            self.event("agent", phase)
        if phase not in {"item.started", "item.completed"}:
            return
        item = event.get("item")
        if not isinstance(item, dict):
            return
        kind = item.get("type")
        state = "started" if phase == "item.started" else "failed" if item.get("status") == "failed" or (kind == "command_execution" and item.get("exit_code") not in {0, None}) else "completed"
        if kind in {"command_execution", "mcp_tool_call"}:
            self.event("agent", kind, state=state)
        if kind != "file_change":
            return
        for change in item.get("changes") or []:
            if not isinstance(change, dict) or not isinstance(change.get("path"), str):
                continue
            file = (self.root / change["path"]).resolve()
            if file.is_relative_to(self.root):
                self.event("agent", kind, file.relative_to(self.root).as_posix(), state)

    def refresh(self):
        if time.monotonic() - self.last_scan >= .7:
            self.scan()
        self.poll_events()

    def snapshot(self):
        self.refresh()
        return {"project": self.root.name, "files": sorted(self.files), "revision": self.revision,
                "activity": list(self.activity), "agent": self.events is not None,
                "design": self.design}


def find_zed():
    desktop = Path("/Applications/Zed.app/Contents/MacOS/cli")
    return shutil.which("zed") or (str(desktop) if desktop.is_file() else None)


def serve(args, workspace=None):
    if workspace is None:
        workspace = Workspace(args.project, args.events, getattr(args, "history", None))
    ready_file = getattr(args, "ready_file", None)
    workspace_lock = Lock()
    entry_path, _, entry_symbol = args.entry.partition("::")
    entry_path = entry_path or next((path for path in sorted(workspace.files) if path.endswith(".py")), "")
    entry_path = entry_path or next(iter(sorted(workspace.files)), "")
    if entry_path:
        workspace.safe_path(entry_path)
    token = secrets.token_urlsafe(24)
    instance = secrets.token_hex(16)
    page = Path(__file__).with_name("index.html").read_bytes().replace(
        b'<body data-mode="demo">', b'<body data-mode="live">', 1
    )
    zed = find_zed()

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            return

        def reply(self, payload, status=200, content_type="application/json; charset=utf-8"):
            content = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)

        def same_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.same_host():
                self.reply({"error": "Unexpected request host"}, 403)
                return
            request = urlsplit(self.path)
            query = parse_qs(request.query)
            if request.path == "/":
                self.reply(page, content_type="text/html; charset=utf-8")
            elif request.path == "/api/health":
                self.reply({"instance": instance})
            elif request.path == "/api/state":
                with workspace_lock:
                    snapshot = workspace.snapshot()
                self.reply({**snapshot, "entry": {"path": entry_path, "symbol": entry_symbol},
                            "canOpen": bool(zed), "token": token,
                            "autoOpen": auto_open_enabled(workspace.root) if ready_file else None,
                            "autoOpenClients": {client: auto_open_enabled(workspace.root,client)
                                                for client in sorted(PROVIDERS)} if ready_file else None})
            elif request.path == "/api/inspect":
                try:
                    focus = int(query["focus"][0]) if "focus" in query else None
                    with workspace_lock:
                        result = workspace.inspect(query.get("path", [""])[0], query.get("symbol", [""])[0], focus)
                    self.reply(result)
                except (OSError, ValueError) as error:
                    self.reply({"error": str(error)}, 404)
            elif request.path == "/api/change":
                path = query.get("path", [""])[0]
                with workspace_lock:
                    change = workspace.change(path)
                self.reply({"path": path, "change": change})
            elif request.path in {"/api/modules", "/api/module", "/api/imports"}:
                try:
                    with workspace_lock:
                        if request.path == "/api/module":
                            result = workspace.architecture_module(query.get("name", [""])[0])
                        else:
                            graph, _, imports = workspace.architecture()
                            result = graph if request.path == "/api/modules" else {
                                "imports": imports.get(query.get("path", [""])[0], [])}
                    self.reply(result)
                except ValueError as error:
                    self.reply({"error": str(error)}, 404)
            else:
                self.reply({"error": "Not found"}, 404)

        def do_POST(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if (not self.same_host() or self.path not in {"/api/open", "/api/auto-open"} or
                    self.headers.get("Origin") != "http://" + host or
                    not secrets.compare_digest(self.headers.get("X-Viewer-Token", ""), token)):
                self.reply({"error": "This action requires the local viewer"}, 403)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length < 4096:
                    raise ValueError("Invalid request size")
                body = json.loads(self.rfile.read(length))
                if self.path == "/api/auto-open":
                    if not ready_file or not isinstance(body, dict) or type(body.get("enabled")) is not bool:
                        raise ValueError("Auto-open needs a managed viewer and a boolean setting")
                    client = body.get("client","codex")
                    if not isinstance(client,str) or client not in PROVIDERS:
                        raise ValueError("Unsupported auto-open client")
                    set_auto_open(workspace.root, body["enabled"], client)
                    self.reply({"client":client,"autoOpen":auto_open_enabled(workspace.root,client)})
                    return
                if not zed:
                    raise ValueError("Zed CLI unavailable")
                with workspace_lock:
                    file = workspace.safe_path(body["path"])
                line = body["line"]
                with file.open("rb") as stream:
                    if type(line) is not int or line < 1 or not any(i == line for i, _ in enumerate(stream, 1)):
                        raise ValueError("Source line does not exist")
                subprocess.Popen([zed, "-e", f"{file}:{line}:1"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (KeyError, OSError, SyntaxError, TypeError, ValueError) as error:
                self.reply({"error": str(error)}, 400)
                return
            self.reply({"ok": True})

    if args.desktop_hooks and (args.events is None or not args.events.is_file()):
        raise ValueError("--desktop-hooks requires an existing --events file.")
    connection = desktop_connection(workspace.root, args.events) if args.desktop_hooks else nullcontext()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server, connection:
        address = f"http://127.0.0.1:{server.server_port}/"
        if ready_file:
            write_json(ready_file, {"url": address, "instance": instance, "pid": os.getpid()})
        stop = Event()
        watcher = None
        if workspace.history:
            def watch():
                while not stop.wait(1):
                    with workspace_lock:
                        workspace.refresh()

            watcher = Thread(target=watch, name="workspace-watcher", daemon=True)
            watcher.start()
        print(address, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            if watcher:
                watcher.join(timeout=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--entry", default="", help="relative Python file::qualified function name")
    parser.add_argument("--events", type=Path, help="optional plugin event log or Codex exec --json output file")
    parser.add_argument("--desktop-hooks", action="store_true", help="connect desktop clients for this project while the viewer runs")
    parser.add_argument("--history", type=Path, help="persist recent file comparisons to this local file")
    parser.add_argument("--ready-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=8765, help="use 0 to choose a free port")
    try:
        serve(parser.parse_args())
    except (OSError, ValueError) as error:
        parser.exit(2, f"Cannot start: {error}\n")
