"""Incremental Python call sites and impact from changed source lines."""
from collections import defaultdict, deque
from difflib import SequenceMatcher


def module_aliases(name):
    return {name, name.removeprefix("src.")}


def prefixes(name):
    parts = name.split(".")
    return {".".join(parts[:end]) for end in range(1, len(parts) + 1)}


class CallIndex:
    def __init__(self, workspace, module_name):
        self.workspace = workspace
        self.module_name = module_name
        self.symbols = {}
        self.incoming = defaultdict(set)
        self.outgoing = {}
        self.importers = defaultdict(set)
        self.dependencies = {}

    def update(self, paths):
        paths = {path for path in paths if path.endswith(".py")}
        sources = set(paths)
        for path in sorted(paths):
            for alias in module_aliases(self.module_name(path)):
                sources.update(self.importers.get(alias, ()))
            for dependency in self.dependencies.pop(path, ()):
                importers = self.importers[dependency]
                importers.discard(path)
                if not importers:
                    del self.importers[dependency]
            self.symbols.pop(path, None)
            if path not in self.workspace.files:
                continue
            symbols = self.workspace.index_symbols(path)
            self.symbols[path] = symbols
            dependencies = {
                prefix for item in symbols.values() for name in item["imports"].values()
                for prefix in prefixes(name)
            }
            for item in symbols.values():
                for expression, _ in item["calls"]:
                    alias, _, tail = expression.partition(".")
                    if tail and alias in item["imports"]:
                        dependencies.update(prefixes(item["imports"][alias] + "." + tail))
            self.dependencies[path] = dependencies
            for name in dependencies:
                self.importers[name].add(path)
        for path in sorted(sources):
            for target, site in self.outgoing.pop(path, ()):
                sites = self.incoming[target]
                sites.discard(site)
                if not sites:
                    del self.incoming[target]
            symbols = self.symbols.get(path, {})
            outgoing = set()
            for symbol, item in symbols.items():
                for expression, line in item["calls"]:
                    target = expression and self.workspace.resolve(path, item, expression, symbols, self.symbols.get)
                    if target:
                        key = target[:2]
                        site = (path, symbol, line)
                        self.incoming[key].add(site)
                        outgoing.add((key, site))
            if outgoing:
                self.outgoing[path] = outgoing

    def upstream(self, roots):
        seen = set(roots)
        queue = deque((target, 0) for target in sorted(seen))
        sites = []
        while queue:
            target, depth = queue.popleft()
            for path, symbol, line in sorted(self.incoming.get(target, ())):
                key = (path, symbol)
                if key not in seen:
                    seen.add(key)
                    queue.append((key, depth + 1))
                item = self.symbols[path][symbol]
                sites.append({"path": path, "symbol": symbol, "line": line, "depth": depth + 1,
                              "target": {"path": target[0], "symbol": target[1]},
                              "start": item["start"], "end": item["end"]})
                if len(sites) == 160:
                    return sites
        return sites


def changed_lines(before, after):
    if before is None or after is None:
        return [], []
    try:
        left = before.decode().splitlines()
        right = after.decode().splitlines()
    except UnicodeError:
        return [], []
    old, new = [], []
    for tag, i, j, k, l in SequenceMatcher(None, left, right).get_opcodes():
        if tag != "equal":
            if i < j:
                old.append((i + 1, j))
            if k < l:
                new.append((k + 1, l))
    return old, new


def touched_symbols(symbols, ranges):
    # Claim nested definitions first so a change inside one needn't mark its enclosing function.
    remaining = ranges[:]
    touched = set()
    for name, item in sorted(symbols.items(), key=lambda row: row[1]["end"] - row[1]["start"]):
        start, end = item["start"], item["end"]
        next_ranges = []
        for first, last in remaining:
            if first <= end and start <= last:
                touched.add(name)
                if first < start:
                    next_ranges.append((first, start - 1))
                if end < last:
                    next_ranges.append((end + 1, last))
            else:
                next_ranges.append((first, last))
        remaining = next_ranges
        if not remaining:
            break
    return touched


def turn_impact(workspace, pairs, prior):
    symbols, locations, old_symbols = [], [], {}
    for path, (before, after) in sorted(pairs.items()):
        old_lines, new_lines = changed_lines(before, after)
        old = workspace.snapshot_symbols(path, before)
        new = workspace.snapshot_symbols(path, after)
        old_symbols[path] = old
        names = touched_symbols(old, old_lines) | touched_symbols(new, new_lines)
        for name in sorted(names):
            if len(symbols) >= 160:
                break
            item = new.get(name) or old[name]
            symbols.append({"path": path, "symbol": name, "line": item["line"], "removed": name not in new})
            anchor = old.get(name) if before else new.get(name)
            if anchor:
                locations.append([path, anchor["start"], anchor["end"], "direct"])
        for start, end in (old_lines if before else new_lines)[:64]:
            locations.append([path, start, end, "direct"])
    roots = {(row["path"], row["symbol"]) for row in symbols}
    callers = workspace.call_index.upstream(roots)
    sites = {(row["path"], row["symbol"], row["line"], row["target"]["path"], row["target"]["symbol"])
             for row in callers}
    for symbol in symbols:
        if symbol["removed"]:
            for row in prior.get((symbol["path"], symbol["symbol"]), ()):
                target = row["target"]
                key = (row["path"], row["symbol"], row["line"], target["path"], target["symbol"])
                if key not in sites and len(callers) < 160:
                    sites.add(key)
                    callers.append(row)
    for row in callers:
        old = old_symbols.get(row["path"], {}).get(row["symbol"])
        start, end = (old["start"], old["end"]) if old else (row["start"], row["end"])
        locations.append([row["path"], start, end, "upstream"])
    return {"symbols": symbols, "callers": callers, "locations": locations}
