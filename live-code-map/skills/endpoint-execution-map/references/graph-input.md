# Graph input and viewer

Create UTF-8 JSON following this example. Keep IDs stable across runs, and use descriptive module names from the repository.

```json
{
  "title": "POST /orders",
  "revision": "working tree based on abc1234",
  "entry": "orders.create",
  "nodes": [
    {
      "id": "orders.create",
      "module": "HTTP / Orders",
      "label": "Create order",
      "summary": "Validate the request and pass it to the application service.",
      "source": [
        {"path": "internal/http/routes.go", "line": 31, "label": "Route registration"},
        {"path": "internal/http/orders.go", "line": 45, "label": "Handler"}
      ]
    },
    {
      "id": "checkout.save",
      "module": "Checkout",
      "label": "Persist order",
      "summary": "Insert the order in the open transaction.",
      "source": [{"path": "internal/checkout/service.go", "line": 88, "label": "Write order"}]
    }
  ],
  "edges": [
    {"from": "orders.create", "to": "checkout.save", "label": "When validation passes", "evidence": "static", "basis": "The handler calls the checkout service after validation."}
  ],
  "scenarios": [
    {"label": "Valid order", "evidence": "static", "basis": "Source walk with a valid request.", "steps": ["orders.create", "checkout.save"]}
  ]
}
```

- A source location has a checkout-relative path, a one-based line, and a label. Use an empty source list for a boundary whose source is unavailable and explain the gap in its summary. Keep a call-site location on the nearby verified step.
- Evidence must be `observed`, `static`, or `unconfirmed`. Capture the evidence basis in plain language. Label conditional, exceptional, async, and repeat edges with the actual trigger. Scenario steps must follow edges in order, and can revisit nodes. Create a scenario for each input the user wants to walk through. A partial scenario can end at a named boundary. Add alternatives as edges even when a scenario does not traverse them.
- For multiple edges between the same pair of nodes, give the edges distinct string `id` values. Set the scenario's `via` array to one value per transition with the chosen edge ID where required and `null` where the edge is unique.
- Revision is display metadata. For a dirty checkout, label it as a working-tree snapshot. Source positions point to the checkout at generation, so regenerate when relevant files move. Runtime evidence may come from a different revision only if that difference is explicit.
- Report the graph's coverage in terms of scenarios, settings, and boundaries. Having indexed a repository does not establish execution coverage.

Run the bundled script with Python 3.9 or later. Choose a new output directory for each build.

```bash
python3 <skill-dir>/scripts/render.py graph.json --repo /absolute/repo --out /absolute/trace-view
```

Open `trace-view/index.html` in a desktop browser with the companion files in the same directory. Module pages and the search index use local script chunks. If a browser blocks local subresources, serve only the generated directory on loopback with `python3 -m http.server --bind 127.0.0.1 --directory /absolute/trace-view`.

The source action uses the VS Code desktop URI handler, and the panel shows the absolute location for other editors. The generator checks that each source file resolves inside the checkout and that the line exists. By default the viewer stores locations rather than source contents. Add `--snippets` when short inline source excerpts are wanted. The bundle is local by default and contains checkout paths and the supplied evidence text. Keep excerpts and evidence appropriate for anyone who will receive it.

The viewer shows up to 40 steps per module page and 20 incoming or outgoing links at a time. Search uses a compact endpoint index, loaded on first use, and returns up to 40 matching steps. Split unusually large traces by related endpoints or scenarios if the navigation index itself becomes unwieldy.
