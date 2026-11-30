#!/usr/bin/env python3
"""Local-only prototype for watching and inspecting Python source."""
import argparse
import ast
from collections import Counter, deque
from contextlib import nullcontext
from difflib import unified_diff
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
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

from hooks.capture import PROMPT_LIMIT, PROVIDERS, auto_open_enabled, desktop_connection, set_auto_open
from history import MAX_CHANGES, MAX_FILE_SIZE, MAX_SNAPSHOT, load_history, project_path, save_history, write_json
from execution_map import ExecutionMap
from impact import CallIndex, module_aliases, touched_symbols, turn_impact
from turns import MAX_TURNS, TurnLog, event_timestamp, utc_now

SKIP = {".git", ".venv", ".agents", ".codex", "venv", "__pycache__", "node_modules", "build", "dist"}
DEFINITION = (ast.FunctionDef, ast.AsyncFunctionDef)
SNAPSHOT_LIMIT = MAX_SNAPSHOT
BASELINE_BUDGET = 24_000_000
TEXT_SUFFIXES = {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt",
                 ".rb", ".php", ".c", ".h", ".cpp", ".hpp", ".swift", ".vue", ".svelte", ".sql",
                 ".css", ".html", ".md"}
HOOK_KINDS = {"session.started", "session.ended", "session.idle", "turn.started", "turn.completed",
              "turn.failed", "turn.interrupted", "subagent.started",
              "subagent.ended", "file_change", "file_read", "command_execution", "mcp_tool_call"}
TURN_END = {"turn.completed", "turn.failed", "turn.interrupted", "session.idle", "session.ended"}


def valid_hash(value, length):
    return isinstance(value, str) and len(value) == length and all(c in "0123456789abcdef" for c in value)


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
                    "start": min((item.lineno for item in node.decorator_list), default=node.lineno),
                    "end": node.end_lineno,
                    "imports": imports | import_names(children, path), "body": node.body,
                }
                collect(node.body, qualified + ".", class_name)

    collect(tree.body)
    return code.splitlines(), symbols


class Workspace:
    def __init__(self, root, events=None, history=None, execution_map=None):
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
        self.change_versions = {}
        self.turn_baselines = {}
        self.turn_changes = {}
        self.turns = TurnLog()
        self.exec_session = ""
        self.call_index = CallIndex(self, module_name)
        self.execution_map = ExecutionMap(self.root, execution_map)
        self.activity = deque(maxlen=48)
        self.design = None
        self.sequence = 0
        self.revision = 0
        self.last_scan = 0.0
        self.offset = 0
        self.log_identity = None
        self.replay_until = 0
        if self.events is not None:
            try:
                stats = self.events.stat()
                self.log_identity = (stats.st_dev, stats.st_ino)
                self.replay_until = stats.st_size
            except OSError:
                pass
        self.scan()
        if self.history:
            load_history(self.history, self)

    def event(self, source, kind, path="", state="", provider="", session="", at="", timestamp=""):
        self.sequence += 1
        event = {
            "id": self.sequence, "source": source, "kind": kind, "path": path, "state": state,
            "provider": provider, "session": session, "time": at or time.strftime("%H:%M:%S"),
            "timestamp": timestamp or utc_now(),
        }
        self.activity.appendleft(event)
        return event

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
                    for key in module_aliases(mod):
                        modules.setdefault(key, []).append(path)
        changed = {path for path in wanted if self.files.get(path) != wanted[path]}
        removed = self.files.keys() - wanted.keys()
        initialized = bool(self.last_scan)
        previous_files = self.files
        self.files = wanted
        self.modules = modules
        previous_snapshots = {}
        for path in changed | removed:
            before = self.baseline.pop(path, None)
            if before is not None:
                previous_snapshots[path] = before
                self.baseline_size -= len(before)
        for path in sorted(removed):
            self.dependency_sources.pop(path, None)
            if initialized:
                self.record_save(path, previous_files[path], previous_snapshots.get(path), b"")
        if initialized and (changed or removed):
            self.revision += 1
            for path in sorted(changed):
                self.event("workspace", "modified" if path in previous_files else "added", path)
            for path in sorted(removed):
                self.event("workspace", "removed", path)
                self.cache.pop(path, None)
                self.failures.pop(path, None)
        for path in sorted(changed):
            needed = wanted[path][1]
            if initialized and needed <= min(SNAPSHOT_LIMIT, BASELINE_BUDGET):
                while self.baseline_size + needed > BASELINE_BUDGET:
                    oldest_path = next(iter(self.baseline))
                    self.baseline_size -= len(self.baseline.pop(oldest_path))
            capacity = min(SNAPSHOT_LIMIT, BASELINE_BUDGET - self.baseline_size)
            content = self.read_snapshot(path) if initialized or needed <= capacity else None
            if content is not None and len(content) <= capacity:
                self.baseline[path] = content
                self.baseline_size += len(content)
            if initialized:
                self.record_save(path, previous_files.get(path), previous_snapshots.get(path), content)
        self.call_index.update(changed | removed)
        self.last_scan = time.monotonic()
        if self.history and initialized and (changed or removed):
            self.persist_history()

    def persist_history(self):
        if self.history:
            try:
                save_history(self.history, self)
            except OSError as error:
                print(f"Cannot save history: {error}", file=sys.stderr)

    def read_snapshot(self, path):
        try:
            with self.safe_path(path).open("rb") as stream:
                content = stream.read(MAX_FILE_SIZE + 1)
        except (OSError, ValueError):
            return None
        if len(content) <= MAX_FILE_SIZE and b"\x00" not in content:
            return content
        return None

    def git_snapshot(self, path):
        def git(*args):
            return subprocess.run(["git", "-C", self.root, *args], check=True,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=2).stdout

        try:
            # The ./ prefix makes the lookup relative to a viewer rooted in a subdirectory.
            blob = git("rev-parse", "--verify", f"HEAD:./{path}").strip().decode("ascii")
            if int(git("cat-file", "-s", blob)) > MAX_FILE_SIZE:
                return None
            content = git("cat-file", "blob", blob)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return content if b"\x00" not in content else None

    def previous_snapshot(self, path, version, cached):
        if version is None:
            return b""
        if cached is not None:
            return cached
        if path in self.change_versions and self.change_versions[path] == version:
            _, content = self.changes[path]
            if content is not None:
                return content
        return self.git_snapshot(path)

    def record_save(self, path, version, before, after):
        previous = self.previous_snapshot(path, version, before)
        self.remember_change(path, previous, after)
        self.change_versions[path] = self.files.get(path)
        owner, original = self.turn_baselines.get(path, (None, previous))
        if owner is None and len(self.turns.active) == 1:
            candidate, turn = next(iter(self.turns.active.items()))
            if turn["capture"]:
                owner = candidate
        if owner in self.turns.active:
            turn = self.turns.active[owner]
            original = turn["pairs"].get(path, (original, None))[0]
            self.remember_change(path, original, after, scope="turn")
            old = self.call_index.symbols.get(path, {})
            current = self.snapshot_symbols(path, after) if old else {}
            removed = old.keys() - current.keys() if after is not None else set()
            prior = turn["prior"]
            for name in sorted(removed)[:32]:
                key = (path, name)
                if key not in prior and len(prior) < 32:
                    prior[key] = self.call_index.upstream([key])
            self.turns.update(turn, path, (original, after))
        else:
            self.turn_changes.pop(path, None)

    def index_symbols(self, path):
        try:
            _, symbols = parse(path, self.safe_path(path))
        except (OSError, SyntaxError, UnicodeError, ValueError, RecursionError):
            return {}
        for item in symbols.values():
            del item["body"]
        return symbols

    @staticmethod
    def snapshot_symbols(path, content):
        if content and path.endswith(".py"):
            try:
                return parse_text(path, content.decode())[1]
            except (SyntaxError, UnicodeError, ValueError, RecursionError):
                pass
        return {}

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

    def remember_change(self, path, before, after, scope="save"):
        changes = self.turn_changes if scope == "turn" else self.changes
        changes.pop(path, None)
        changes[path] = (before, after)
        if len(changes) > MAX_CHANGES:
            oldest = next(iter(changes))
            del changes[oldest]
            if scope == "save":
                self.change_versions.pop(oldest, None)

    def change(self, path, scope="save"):
        changes = self.turn_changes if scope == "turn" else self.changes
        if path not in changes:
            return None
        return self.comparison(*changes[path])

    @staticmethod
    def comparison(before, after):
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

    def resolve(self, path, symbol, expression, local, lookup=None):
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
            if lookup is not None:
                found = lookup(paths[0]) or {}
            else:
                _, found, issue = self.read(paths[0])
                if issue:
                    continue
            if candidate in found:
                return paths[0], candidate, found[candidate]
        return None

    def inspect(self, path, name, focus=None):
        lines, symbols, issue = self.read(path)
        if not name and focus is not None:
            name = next(iter(touched_symbols(symbols, [(focus, focus)])), "")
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
        before, after = self.changes.get(path, (None, None))
        if (item and before is not None and after is not None and not issue
                and (self.change_versions.get(path) == self.files[path] or after == self.baseline.get(path))):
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
            "change": self.change(path), "turnChange": self.change(path, "turn"),
            "callChanges": changed_calls, "python": path.endswith(".py"),
        }

    def poll_events(self):
        if self.events is None:
            return
        try:
            with self.events.open("rb") as stream:
                stats = os.fstat(stream.fileno())
                identity = (stats.st_dev, stats.st_ino)
                if identity != self.log_identity or stats.st_size < max(self.offset, self.replay_until):
                    self.offset = 0
                    self.replay_until = 0
                    self.log_identity = identity
                stream.seek(self.offset)
                # Read bounded batches. Leave a partial, currently written line for the next poll.
                batch = stream.read(2_000_000)
                end = batch.rfind(b"\n")
                if end < 0:
                    if len(batch) == 2_000_000:
                        self.offset += len(batch)
                    return
                position = self.offset
                self.offset += end + 1
        except OSError:
            return
        for line in batch[:end + 1].splitlines(keepends=True):
            position += len(line)
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    self.decode_event(event, track_turn=position > self.replay_until)
            except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
                continue

    def turn_summaries(self):
        return self.turns.summaries()

    def build_turn_report(self, turn):
        diffs = {}
        truncated = turn.get("truncated", False)
        for path, pair in turn["pairs"].items():
            change = self.comparison(*pair)
            lines = []
            size = 0
            for line in change["lines"][:120]:
                shortened = line[:512]
                size += len(shortened.encode()) + 4
                if size > 16_000:
                    break
                lines.append(shortened)
            diffs[path] = {**change, "lines": lines,
                           "truncated": change["truncated"] or lines != change["lines"]}
        impact = turn_impact(self, turn["pairs"], turn["prior"])
        return {
            **self.turns.metadata(turn), **impact, "events": turn["events"], "notes": turn["notes"],
            "diffs": diffs, "truncated": truncated,
        }

    def turn_report(self, identifier):
        report = self.turn_details(identifier)
        self.execution_map.refresh()
        return {**{key: value for key, value in report.items() if key != "locations"},
                "endpoints": self.execution_map.match(report["locations"])}

    def turn_details(self, identifier):
        report = self.turns.completed.get(identifier)
        if report is None:
            turn = next((item for item in self.turns.active.values() if item["id"] == identifier), None)
            if turn is None:
                raise ValueError("Turn is no longer available")
            report = self.build_turn_report(turn)
        return report

    def execution_chain(self, identifier, turn):
        self.execution_map.refresh()
        locations = self.turn_details(turn)["locations"] if turn else []
        return self.execution_map.match(locations, identifier)[0]

    def finish_turn(self, owner, timestamp, status):
        if owner not in self.turns.active:
            return
        turn = self.turns.active[owner]
        if turn["capture"] or any(editor == owner for editor, _ in self.turn_baselines.values()):
            self.scan()
        for path, (editor, _) in list(self.turn_baselines.items()):
            if editor == owner:
                del self.turn_baselines[path]
        self.turns.finish(owner, timestamp, status, self.build_turn_report(turn))
        self.persist_history()

    def start_turn(self, owner, timestamp, prompt="", native=""):
        if len(self.turns.active) >= MAX_TURNS:
            self.finish_turn(next(iter(self.turns.active)), timestamp, "interrupted")
        return self.turns.start(owner, timestamp, prompt, native)

    def hook_event(self, event, track_turn):
        provider, kind = event.get("provider"), event.get("kind")
        if provider not in PROVIDERS or kind not in HOOK_KINDS:
            return
        status = event.get("state", "")
        if status not in {"", "started", "returned", "failed", "completed"}:
            return
        session = event.get("session", "")
        session = session if valid_hash(session, 8) else ""
        native = event.get("turn")
        native = native if valid_hash(native, 16) else ""
        at = event.get("at", "")
        at = at if isinstance(at, str) and len(at) == 8 and all(c in "0123456789:" for c in at) else ""
        timestamp = event_timestamp(event.get("timestamp"))
        owner = (provider, session)
        turn = self.turns.active.get(owner) if track_turn else None
        if track_turn:
            if kind == "turn.started":
                prompt = event.get("prompt")
                prompt = " ".join(prompt[:PROMPT_LIMIT * 4].split())[:PROMPT_LIMIT] if isinstance(prompt, str) else ""
                if turn and (not native or (turn["native"] and native != turn["native"])):
                    self.finish_turn(owner, timestamp, "interrupted")
                    turn = None
                if turn is None:
                    turn = self.start_turn(owner, timestamp, prompt, native)
                elif not turn["prompt"]:
                    turn["prompt"] = prompt
            elif kind in {"file_change", "command_execution"} and turn is None:
                turn = self.start_turn(owner, timestamp, native=native)
            if turn and native and turn["native"] and native != turn["native"]:
                turn = None

        paths = event.get("paths") or [""]
        if isinstance(paths, list):
            for path in paths[:8]:
                if path != "" and (not project_path(path) or len(path) > 512
                                   or not (self.root / path).resolve().is_relative_to(self.root)):
                    continue
                activity = self.event("agent", kind, path, status, provider, session, at, timestamp)
                if turn is not None:
                    self.turns.event(turn, activity)
                    if kind == "file_change" and path and path not in self.turn_baselines:
                        if len(self.turn_baselines) >= MAX_CHANGES:
                            oldest = next(iter(self.turn_baselines))
                            editor, _ = self.turn_baselines.pop(oldest)
                            self.turns.active[editor]["truncated"] = True
                        before = self.previous_snapshot(path, self.files.get(path), self.baseline.get(path))
                        self.turn_baselines[path] = (owner, before)
        if turn is not None:
            if kind == "command_execution":
                turn["capture"] = True
            if kind in TURN_END:
                status = {"turn.failed": "failed", "turn.interrupted": "interrupted",
                          "session.ended": "interrupted"}.get(kind, "completed")
                self.finish_turn(owner, timestamp, status)

    def decode_event(self, event, track_turn=True):
        phase = event.get("type")
        if phase == "live-code-map.design":
            note = {key: event.get(key) for key in ("decision", "reason", "flow")}
            if all(isinstance(value, str) and 0 < len(value) <= 400 for value in note.values()):
                self.design = note
                timestamp = event_timestamp(event.get("timestamp"))
                provider, session = event.get("provider"), event.get("session")
                turn = None
                if track_turn:
                    if isinstance(provider, str) and valid_hash(session, 8):
                        turn = self.turns.active.get((provider, session))
                    elif len(self.turns.active) == 1:
                        turn = next(iter(self.turns.active.values()))
                activity = self.event("agent", "design", timestamp=timestamp)
                if turn is not None:
                    turn["notes"] = [*turn["notes"][-7:], {**note, "timestamp": timestamp}]
                    self.turns.event(turn, activity)
            return
        if phase == "live-code-map.hook":
            self.hook_event(event, track_turn)
            return
        if phase == "thread.started" and isinstance(event.get("thread_id"), str):
            self.exec_session = hashlib.sha256(event["thread_id"].encode()).hexdigest()[:8]
            return
        normalized = {"provider": "codex", "session": self.exec_session}
        if phase in {"turn.started", "turn.completed", "turn.failed"}:
            self.hook_event({**normalized, "kind": phase}, track_turn)
        if phase not in {"item.started", "item.completed"}:
            return
        item = event.get("item")
        if not isinstance(item, dict):
            return
        kind = item.get("type")
        state = "started" if phase == "item.started" else "failed" if item.get("status") == "failed" or (kind == "command_execution" and item.get("exit_code") not in {0, None}) else "completed"
        if kind in {"command_execution", "mcp_tool_call"}:
            self.hook_event({**normalized, "kind": kind, "state": state}, track_turn)
        if kind != "file_change":
            return
        paths = []
        for change in item.get("changes") or []:
            if not isinstance(change, dict) or not isinstance(change.get("path"), str):
                continue
            file = (self.root / change["path"]).resolve()
            if file.is_relative_to(self.root):
                paths.append(file.relative_to(self.root).as_posix())
        self.hook_event({**normalized, "kind": kind, "state": state, "paths": paths}, track_turn)

    def refresh(self):
        self.poll_events()
        if time.monotonic() - self.last_scan >= .7:
            self.scan()

    def snapshot(self):
        self.refresh()
        self.execution_map.refresh()
        turns = self.turn_summaries()
        sessions = list({(row["provider"], row["session"]): {
            "provider": row["provider"], "session": row["session"]
        } for row in turns}.values())
        return {"project": self.root.name, "files": sorted(self.files), "revision": self.revision,
                "activity": list(self.activity), "agent": self.events is not None,
                "design": self.design, "turns": turns, "sessions": sessions,
                "executionMap": {**self.execution_map.status, "revision": self.execution_map.revision,
                                 "chains": self.execution_map.catalog()}}


def find_zed():
    desktop = Path("/Applications/Zed.app/Contents/MacOS/cli")
    return shutil.which("zed") or (str(desktop) if desktop.is_file() else None)


def serve(args, workspace=None):
    if workspace is None:
        workspace = Workspace(args.project, args.events, getattr(args, "history", None),
                              getattr(args, "architecture", None))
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
                    turn_change = workspace.change(path, "turn")
                self.reply({"path": path, "change": change, "turnChange": turn_change})
            elif request.path == "/api/turn":
                try:
                    with workspace_lock:
                        report = workspace.turn_report(query.get("id", [""])[0])
                    self.reply(report)
                except ValueError as error:
                    self.reply({"error": str(error)}, 404)
            elif request.path == "/api/execution-chain":
                try:
                    with workspace_lock:
                        result = workspace.execution_chain(int(query.get("id", [""])[0]),
                                                           query.get("turn", [""])[0])
                    self.reply(result)
                except ValueError as error:
                    self.reply({"error": str(error)}, 404)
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
        if workspace.history or workspace.events:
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
    parser.add_argument("--architecture", type=Path, help="architecture or endpoint graph JSON for this checkout")
    parser.add_argument("--desktop-hooks", action="store_true", help="connect desktop clients for this project while the viewer runs")
    parser.add_argument("--history", type=Path, help="persist recent file comparisons to this local file")
    parser.add_argument("--ready-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=8765, help="use 0 to choose a free port")
    try:
        serve(parser.parse_args())
    except (OSError, ValueError) as error:
        parser.exit(2, f"Cannot start: {error}\n")
