"""Read local endpoint maps and match steps against turn source ranges."""
from collections import defaultdict
import json

from history import project_path

MAX_MAP_BYTES = 4_000_000


def local_json(path):
    if not path.is_file():
        raise ValueError("Map must be a local JSON file")
    with path.open("rb") as stream:
        data = stream.read(MAX_MAP_BYTES + 1)
    if len(data) > MAX_MAP_BYTES:
        raise ValueError("Map exceeds 4 MB")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("Map must be a JSON object")
    return result


def objects(value):
    return (item for item in value if isinstance(item, dict)) if isinstance(value, list) else ()


def caption(value, default=""):
    return value[:240] if isinstance(value, str) and value.strip() else default


def source(row):
    if isinstance(row, dict) and project_path(row.get("path")) and type(row.get("line")) is int and row["line"] > 0:
        return {"path": row["path"], "line": row["line"]}
    return None


def graph_chains(graph):
    nodes = {node["id"]: node for node in objects(graph.get("nodes")) if isinstance(node.get("id"), str)}
    title = caption(graph.get("title"), "Execution graph")
    for scenario in objects(graph.get("scenarios")):
        ids = scenario.get("steps")
        if not isinstance(ids, list):
            continue
        steps = []
        for key in ids[:500]:
            node = nodes.get(key, {}) if isinstance(key, str) else {}
            steps.append((caption(node.get("label"), str(key)[:240]),
                          [item for row in objects(node.get("source")) if (item := source(row))][:8]))
        yield title, caption(scenario.get("label")), steps


def chains_from(path, data):
    if "nodes" in data and "scenarios" in data:
        yield from graph_chains(data)
    elif "modules" in data:
        for module in objects(data.get("modules")):
            for chain in objects(module.get("chains")):
                steps = [(caption(step.get("title")), [location] if (location := source(step.get("source"))) else [])
                         for step in list(objects(chain.get("steps")))[:500]]
                yield caption(chain.get("title"), "Execution chain"), caption(module.get("title")), steps
        for trace in list(objects(data.get("traces")))[:32]:
            reference = trace.get("graph")
            if not isinstance(reference, str):
                continue
            try:
                graph = (path.parent / reference).resolve()
                if graph.is_relative_to(path.parent.resolve()):
                    yield from graph_chains(local_json(graph))
            except (OSError, ValueError, RuntimeError):
                continue
    else:
        raise ValueError("Expected architecture modules or an execution graph with scenarios")


class ExecutionMap:
    def __init__(self, root, path):
        self.root = root
        self.paths = [path] if path else [root / ".live-code-map" / name for name in ("architecture.json", "graph.json")]
        self.explicit = path is not None
        self.version = None
        self.revision = 0
        self.chains = []
        self.status = {"files": [], "errors": []}

    def refresh(self):
        paths = [path for path in self.paths if self.explicit or path.is_file()]
        version = []
        for path in paths:
            try:
                info = path.stat()
                version.append((path, info.st_ino, info.st_mtime_ns, info.st_size))
            except OSError:
                version.append((path, None))
        if version == self.version:
            return
        self.version = version
        self.revision += 1
        self.chains = []
        self.status = {"files": [], "errors": []}
        for path in paths:
            try:
                if not self.explicit and not path.resolve().is_relative_to(self.root):
                    raise ValueError("Map must reside inside the checkout")
                data = local_json(path)
                for chain in chains_from(path, data):
                    if len(self.chains) >= 256:
                        break
                    self.chains.append(chain)
                self.status["files"].append(path.name)
            except (OSError, ValueError, RuntimeError) as error:
                self.status["errors"].append(f"{path.name}: {error}")

    def catalog(self):
        return [{"id": index, "title": title, "context": context}
                for index, (title, context, _) in enumerate(self.chains)]

    def match(self, locations, identifier=None):
        if identifier is not None and not 0 <= identifier < len(self.chains):
            raise ValueError("Execution chain is no longer available")
        by_path = defaultdict(list)
        for path, start, end, kind in locations:
            by_path[path].append((start, end, kind))
        endpoints = []
        candidates = enumerate(self.chains) if identifier is None else [(identifier, self.chains[identifier])]
        for index, (title, context, steps) in candidates:
            result = []
            for number, (label, sources) in enumerate(steps, 1):
                hits = [(kind, location) for location in sources
                        for start, end, kind in by_path.get(location["path"], ())
                        if start <= location["line"] <= end]
                kind, location = max(hits, key=lambda item: item[0] == "direct") if hits else ("", next(iter(sources), None))
                result.append({"number": number, "title": label, "source": location, "impact": kind})
            if identifier is not None or any(step["impact"] for step in result):
                endpoints.append({"id": index, "title": title, "context": context, "steps": result})
                if len(endpoints) == 24:
                    break
        return endpoints
