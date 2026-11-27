# Interactive project overview

## Walk the project

1. **Map real boundaries.** Read repository instructions, entrypoint and package manifests, composition roots, route registration and key contracts. Choose up to four overview layers that suit the project, for example clients, runtime, domain and infrastructure. Use the repository's terms and group related feature packages so the overview stays readable. Include a compact inventory for separately packaged modules when it adds coverage.
2. **Ground each visible node and edge.** Give every module an actual entry or at least one representative call chain. Read the caller and callee before claiming a direct call. Describe configuration, async hand-offs and dynamic dispatch with their guards or known boundary. Keep only the relationships needed to orient a new reader in the default view. Add remaining useful relationships to the full view through `primary: false`. Give structural relationships their own kind.
3. **Attach existing execution maps.** Use graph JSON from this skill when available. An existing bundle from the same renderer can also be used. Start with artifacts the user named, earlier task outputs, or graph data linked from the project's documentation. Match the endpoint, checkout and revision before attaching. Use a compatible map as-is on the same snapshot or regenerate from graph JSON after rechecking source positions. If there is no existing map and the user only asks for an overview, representative module chains are sufficient.
4. **Verify navigation.** Check the default relationship view, the detail panel for a module, a chain's source target and each attached trace. Report what you verified and where inspection stopped. Use browser or editor smoke tests when the environment supports them. Give the overview `index.html` and the architecture JSON that can regenerate it. Keep `index.html` with its `traces/` directory.

## Input

Paths in source references are relative to the analyzed checkout. Lines are one-based. Trace artifact paths are absolute or relative to the architecture JSON.

```json
{
  "project": "Example",
  "revision": "working tree based on abc123",
  "layers": [
    {"id": "entry", "title": "Client"},
    {"id": "core", "title": "Server"}
  ],
  "modules": [
    {
      "id": "web", "layer": "entry", "title": "Web", "tech": "TypeScript",
      "about": "Submits orders.",
      "chains": [
        {"title": "Submit an order", "steps": [
          {"title": "Create order request", "text": "Send POST /orders.",
           "source": {"path": "web/orders.ts", "line": 18}}
        ]}
      ]
    },
    {
      "id": "orders", "layer": "core", "title": "Orders API", "tech": "Go",
      "about": "Accepts and persists orders.",
      "chains": [
        {"title": "POST /orders", "steps": [
          {"title": "Parse order", "text": "Decode and validate the request.",
           "source": {"path": "internal/orders/http.go", "line": 35}},
          {"title": "Create order", "text": "Persist the order in the service.",
           "source": {"path": "internal/orders/service.go", "line": 49}}
        ]}
      ]
    }
  ],
  "edges": [
    {"from": "web", "to": "orders", "label": "POST /orders", "text": "The web client calls the HTTP endpoint.",
     "kind": "flow", "primary": true, "source": {"path": "web/orders.ts", "line": 18}}
  ],
  "traces": [
    {"id": "create-order", "title": "POST /orders", "modules": ["web", "orders"], "graph": "./orders.graph.json"}
  ]
}
```

- Layer, module and trace IDs are lowercase alphanumeric words separated by hyphens. Array order controls the initial layout. Each layer has at least one module. A module chain may have a single step when only an entry can be confirmed.
- Edges have `kind: "flow"` (default) or `"structural"` (wiring, background or scope relationships). `primary` defaults to true. Selection highlights direct connections, and upstream/downstream mode follows the recorded graph transitively. The canvas supports zoom and scrolling.
- An optional `inventory` adds an expandable list to a selected module. Its fields are `module`, `title`, and `items`, each with `title`, optional `note`, and `source`.
- `traces` is optional. Each entry specifies either `graph` (the execution graph JSON) or `bundle` (a generated execution-map directory or its `index.html`). The renderer reads the known viewer and its data chunks, rechecks the referenced source in the supplied checkout, and writes a self-contained directory with local trace pages. Use graph JSON for artifacts from a different checkout or an unsupported viewer format.

## Render

```bash
python3 <skill-dir>/scripts/render_architecture.py overview.json --repo /absolute/project --out /absolute/overview
```

Use Python 3.9 or later. Choose a fresh output directory. Add `--snippets` for short inline source excerpts. The source actions target the local VS Code URI handler and the step details display the file and line. Open the overview with its companion trace files. The endpoint renderer remains available as described in [Execution graph input](graph-input.md).
