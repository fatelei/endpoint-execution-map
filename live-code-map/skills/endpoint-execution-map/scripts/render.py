#!/usr/bin/env python3
"""Build an offline execution map from source-backed graph JSON."""

import argparse
import json
from pathlib import Path
from urllib.parse import quote

PAGE_SIZE = 40
EVIDENCE = {"observed", "static", "unconfirmed"}
ASSETS = Path(__file__).resolve().parents[1] / "assets"


def expect(condition, message):
    if not condition:
        raise ValueError(message)


def js_data(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")


def source_location(ref, repo, snippets, files):
    path = Path(ref["path"])
    expect(not path.is_absolute(), f"Source must be relative: {path}")
    full = (repo / path).resolve()
    expect(full.is_relative_to(repo) and full.is_file(), f"Missing or out-of-repo source: {path}")
    if full not in files:
        files[full] = full.read_text(encoding="utf-8", errors="replace").splitlines()
    lines = files[full]
    line = ref["line"]
    expect(type(line) is int and 1 <= line <= len(lines), f"Invalid line for {path}: {line}")
    editor_path = full.as_posix()
    if full.drive:
        editor_path = editor_path.removeprefix("/")
    result = {
        "label": ref["label"],
        "location": f"{full}:{line}",
        "url": f"vscode://file/{quote(editor_path, safe='/:')}:{line}:1",
    }
    if snippets:
        start = max(0, line - 3)
        stop = min(len(lines), line + 2)
        result["excerpt"] = "\n".join(
            f"{'>' if i + 1 == line else ' '} {i + 1:>5}  {lines[i]}"
            for i in range(start, stop)
        )
    return result


def build(graph, repo, snippets):
    groups = {}
    nodes = {}
    search = []
    chunks = {}
    files = {}
    for row in graph["nodes"]:
        node_id = row["id"]
        expect(isinstance(node_id, str) and node_id and node_id not in nodes, f"Invalid or duplicate node ID: {node_id}")
        module = row["module"]
        sources = [source_location(ref, repo, snippets, files) for ref in row["source"]]
        group = groups.setdefault(module, {"label": module, "pages": []})
        if not group["pages"] or len(chunks[group["pages"][-1]]) == PAGE_SIZE:
            page = f"module-{len(chunks) + 1}"
            group["pages"].append(page)
            chunks[page] = []
        page = group["pages"][-1]
        target = {"id": node_id, "label": row["label"], "module": module, "page": page}
        node = {**target, "summary": row["summary"], "sources": sources, "incoming": [], "outgoing": []}
        nodes[node_id] = (target, node)
        chunks[page].append(node)
        search.append({**target, "terms": " ".join(ref["path"] for ref in row["source"])})

    entry = graph["entry"]
    expect(entry in nodes, f"Entry node missing: {entry}")
    pairs = {}
    edge_ids = set()
    for index, edge in enumerate(graph["edges"]):
        start, end = edge["from"], edge["to"]
        edge_id = edge.get("id", index)
        expect(start in nodes and end in nodes, f"Edge references an unknown node: {start} -> {end}")
        expect(edge["evidence"] in EVIDENCE, f"Invalid edge evidence: {start} -> {end}")
        if "id" in edge:
            expect(isinstance(edge_id, str) and edge_id, f"Invalid edge ID: {edge_id}")
        expect(edge_id not in edge_ids, f"Duplicate edge ID: {edge_id}")
        edge_ids.add(edge_id)
        pairs.setdefault((start, end), []).append(edge_id)
        description = {"id": edge_id, **{key: edge[key] for key in ("label", "evidence", "basis")}}
        nodes[start][1]["outgoing"].append({**description, "target": nodes[end][0]})
        nodes[end][1]["incoming"].append({**description, "target": nodes[start][0]})

    scenarios = []
    for scenario in graph["scenarios"]:
        steps = scenario["steps"]
        expect(steps and all(step in nodes for step in steps), f"Missing or invalid scenario steps: {scenario['label']}")
        expect(scenario["evidence"] in EVIDENCE, f"Invalid scenario evidence: {scenario['label']}")
        via = scenario.get("via", [None] * (len(steps) - 1))
        expect(len(via) == len(steps) - 1, f"Invalid scenario edge count: {scenario['label']}")
        transitions = []
        for start, end, selected in zip(steps, steps[1:], via):
            options = pairs.get((start, end), [])
            if selected is None and len(options) == 1:
                selected = options[0]
            expect(selected in options, f"Scenario needs a valid edge for {start} -> {end}: {scenario['label']}")
            transitions.append(selected)
        scenarios.append({
            **{key: scenario[key] for key in ("label", "evidence", "basis")},
            "steps": [nodes[step][0] for step in steps],
            "transitions": transitions,
        })

    return {
        "entry": nodes[entry][0],
        "title": graph["title"],
        "revision": graph["revision"],
        "groups": list(groups.values()),
        "scenarios": scenarios,
    }, {**chunks, "search": search}


def write_bundle(output, manifest, chunks):
    template = (ASSETS / "viewer.html").read_text(encoding="utf-8")
    html = template.replace("/*__MANIFEST__*/", js_data(manifest), 1)
    output.mkdir(parents=True, exist_ok=False)
    for name, payload in chunks.items():
        (output / f"{name}.js").write_text(
            f"window.registerTraceChunk({js_data(name)}, {js_data(payload)});\n", encoding="utf-8"
        )
    (output / "index.html").write_text(html, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--snippets", action="store_true")
    args = parser.parse_args()
    try:
        graph = json.loads(args.graph.read_text(encoding="utf-8"))
        manifest, chunks = build(graph, args.repo.resolve(strict=True), args.snippets)
        write_bundle(args.out, manifest, chunks)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, f"Cannot build execution map: {error}\n")
    print(args.out / "index.html")


if __name__ == "__main__":
    main()
