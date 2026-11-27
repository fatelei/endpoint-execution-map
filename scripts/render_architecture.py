#!/usr/bin/env python3
"""Build an interactive project overview and its attached execution maps."""

import argparse
import json
import re
from pathlib import Path

from render import ASSETS, build as build_trace, expect, js_data, source_location, write_bundle


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def identifier(value):
    expect(isinstance(value, str) and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value), f"Invalid ID: {value}")
    return value


def keyed(rows):
    result = {}
    for row in rows:
        key = identifier(row["id"])
        expect(key not in result, f"Duplicate ID: {key}")
        result[key] = row
    return result


def local_file(directory, name):
    file = (directory / name).resolve(strict=True)
    expect(file.is_relative_to(directory) and file.is_file(), f"Trace file must be inside its bundle: {name}")
    return file.read_text(encoding="utf-8")


def verify_trace_targets(manifest, chunks):
    targets = {}
    for group in manifest["groups"]:
        for page in group["pages"]:
            for node in chunks[page]:
                key = node["id"]
                expect(key not in targets, f"Duplicate execution-map node: {key}")
                expect(node["page"] == page and node["module"] == group["label"],
                       f"Node {key} does not match its execution-map module page")
                targets[key] = {field: node[field] for field in ("id", "label", "module", "page")}

    def checked(target):
        key = target["id"]
        canonical = targets.get(key)
        expect(canonical is not None and all(target.get(field) == value for field, value in canonical.items()),
               f"Invalid execution-map target: {key}")
        return canonical

    manifest["entry"] = checked(manifest["entry"])
    for scenario in manifest["scenarios"]:
        scenario["steps"] = [checked(step) for step in scenario["steps"]]
    chunks["search"] = [{**checked(row), "terms": row["terms"]} for row in chunks["search"]]
    for group in manifest["groups"]:
        for page in group["pages"]:
            for node in chunks[page]:
                for edge in [*node["incoming"], *node["outgoing"]]:
                    edge["target"] = checked(edge["target"])


def previous_trace(path, repo, snippets):
    """Import data from an existing execution-map bundle using the bundled viewer."""
    if path.is_file():
        expect(path.name == "index.html", f"Expected execution-map index.html: {path}")
        path = path.parent
    directory = path.resolve(strict=True)
    html = local_file(directory, "index.html")
    template = (ASSETS / "viewer.html").read_text(encoding="utf-8")
    before, after = template.split("/*__MANIFEST__*/", 1)
    expect(html.startswith(before) and html.endswith(after), f"Unrecognized execution-map viewer at {path}; use its graph JSON")
    manifest = json.loads(html[len(before):-len(after)])
    labels = [group["label"] for group in manifest["groups"]]
    expect(len(labels) == len(set(labels)) and labels, f"Invalid execution-map groups at {path}")
    names = [page for group in manifest["groups"] for page in group["pages"]]
    expect(all(isinstance(name, str) and re.fullmatch(r"module-[1-9][0-9]*", name) for name in names),
           f"Invalid execution-map module names at {path}")
    expect(len(names) == len(set(names)) and names, f"Invalid execution-map module index at {path}")
    chunks = {}
    files = {}
    for name in [*names, "search"]:
        content = local_file(directory, f"{name}.js").strip()
        prefix = f"window.registerTraceChunk({js_data(name)}, "
        expect(content.startswith(prefix) and content.endswith(");"), f"Unrecognized execution-map chunk: {name}")
        rows = json.loads(content[len(prefix):-2])
        expect(isinstance(rows, list), f"Invalid execution-map chunk: {name}")
        if name != "search":
            for node in rows:
                rebased = []
                for ref in node["sources"]:
                    raw_path, line = ref["location"].rsplit(":", 1)
                    full_path = Path(raw_path).resolve(strict=True)
                    expect(full_path.is_relative_to(repo), f"Trace source outside checkout: {raw_path}; use the graph JSON")
                    source = {"label": ref["label"], "path": full_path.relative_to(repo).as_posix(), "line": int(line)}
                    rebased.append(source_location(source, repo, snippets, files))
                node["sources"] = rebased
        chunks[name] = rows
    verify_trace_targets(manifest, chunks)
    return manifest, chunks


def build(spec, repo, base, snippets):
    files = {}

    def locate(ref, label, excerpt=False):
        loc = source_location({**ref, "label": label}, repo, snippets and excerpt, files)
        return {
            "path": ref["path"], "line": ref["line"], "href": loc["url"],
            "absolute": loc["location"].rsplit(":", 1)[0], **({"excerpt": loc["excerpt"]} if "excerpt" in loc else {}),
        }

    layers = keyed(spec["layers"])
    expect(1 <= len(layers) <= 4, "Define one to four overview layers")
    modules = keyed(spec["modules"])
    expect(modules, "Define at least one module")
    module_views = []
    for row in modules.values():
        expect(row["layer"] in layers, f"Unknown layer for module {row['id']}: {row['layer']}")
        chains = []
        for chain in row["chains"]:
            steps = [
                {"title": step["title"], "text": step["text"], **locate(step["source"], step["title"], excerpt=True)}
                for step in chain["steps"]
            ]
            expect(steps, f"Empty call chain: {chain['title']}")
            chains.append({"title": chain["title"], "steps": steps})
        expect(chains, f"Module needs a source-backed entry or call chain: {row['id']}")
        module_views.append({key: row[key] for key in ("id", "layer", "title", "tech", "about")} | {"chains": chains})
    used_layers = {row["layer"] for row in modules.values()}
    expect(set(layers) == used_layers, "Each layer needs at least one module")

    edges = []
    for row in spec["edges"]:
        start, end = row["from"], row["to"]
        expect(start in modules and end in modules and start != end, f"Invalid module relation: {start} -> {end}")
        kind = row.get("kind", "flow")
        primary = row.get("primary", True)
        expect(kind in {"flow", "structural"}, f"Invalid relation kind: {kind}")
        expect(type(primary) is bool, f"Relation primary flag must be boolean: {start} -> {end}")
        edges.append({
            "start": start, "end": end, "label": row["label"], "text": row["text"],
            "kind": kind, "primary": primary, "source": locate(row["source"], row["label"]),
        })

    inventory = spec.get("inventory")
    if inventory is not None:
        expect(inventory["module"] in modules, f"Unknown inventory module: {inventory['module']}")
        inventory = {**inventory, "items": [
            {"title": item["title"], "note": item.get("note", ""), "file": locate(item["source"], item["title"])}
            for item in inventory["items"]
        ]}

    traces = []
    bundles = {}
    for row in keyed(spec.get("traces", [])).values():
        module_ids = row["modules"]
        expect(isinstance(module_ids, list) and module_ids and all(module_id in modules for module_id in module_ids),
               f"Trace {row['id']} needs one or more known modules")
        expect(len(module_ids) == len(set(module_ids)), f"Duplicate module attachment for trace {row['id']}")
        expect(("graph" in row) != ("bundle" in row), f"Trace {row['id']} needs one graph or bundle")
        if "graph" in row:
            bundle = build_trace(read_json(base / row["graph"]), repo, snippets)
        else:
            bundle = previous_trace(base / row["bundle"], repo, snippets)
        trace_id = row["id"]
        bundles[trace_id] = bundle
        traces.append({"id": trace_id, "title": row.get("title", bundle[0]["title"]), "modules": module_ids,
                       "url": f"./traces/{trace_id}/index.html"})

    return {
        "project": spec["project"], "revision": spec["revision"],
        "layers": [{"id": layer["id"], "title": layer["title"]} for layer in layers.values()],
        "modules": module_views, "edges": edges, "inventory": inventory, "traces": traces,
    }, bundles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("architecture", type=Path)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--snippets", action="store_true")
    args = parser.parse_args()
    try:
        spec_file = args.architecture.resolve(strict=True)
        repo = args.repo.resolve(strict=True)
        expect(repo.is_dir(), f"Repository root must be a directory: {repo}")
        overview, bundles = build(read_json(spec_file), repo, spec_file.parent, args.snippets)
        template = (ASSETS / "architecture.html").read_text(encoding="utf-8")
        marker = "/* ARCHITECTURE_DATA */ null"
        expect(template.count(marker) == 1, "Architecture template data slot is missing or repeated")
        html = template.replace(marker, js_data(overview), 1)
        args.out.mkdir(parents=True, exist_ok=False)
        for trace_id, (manifest, chunks) in bundles.items():
            write_bundle(args.out / "traces" / trace_id, manifest, chunks)
        (args.out / "index.html").write_text(html, encoding="utf-8")
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        parser.exit(2, f"Cannot build architecture map: {error}\n")
    print(args.out / "index.html")


if __name__ == "__main__":
    main()
