# Neo4j Graph Visualizer

A read-only Streamlit app for exploring a Neo4j graph database: interactive graph canvas,
table view, charts (bar, scatter, heat map, trend, distribution), ad-hoc Cypher, schema
browser and quick insights - plus a colour panel whose palette you save and reuse. The
same code and the same configuration contract run in three ways:

| Mode | Command | Config source |
| --- | --- | --- |
| Manual / dev | `python -m streamlit run app/main.py` | env vars, `.env`, `.streamlit/secrets.toml` |
| Docker / Compose | `docker compose up -d` | env vars (`-e`, `--env-file`, `docker-compose.yml`) |
| Kubernetes | `kubectl apply -k k8s/overlays/<name>` | ConfigMap + Secret (both injected as env vars) |

Nothing in the app reads a deployment-specific file: every setting is resolved from the
process environment, so a container, a pod and a laptop terminal behave identically.

---

## 1. Quick start (manual)

Requires Python 3.10+ (developed and tested on 3.11). The commands below are PowerShell;
the POSIX equivalents are the `make` targets in the last column of each block.

```powershell
# 1. install
python -m pip install -r requirements.txt -r requirements-dev.txt   # make install

# 2. point the app at your database
Copy-Item .env.example .env
notepad .env                                                        # set NEO4J_URI/USER/PASSWORD

# 3. prove the connection before opening the UI  (make smoke)
python scripts/smoke_connect.py --schema

# 4. run
python -m streamlit run app/main.py                                 # make run
```

Then open <http://127.0.0.1:8501>. The sidebar holds the connection panel and a
**Colours** expander; the tabs are
**Graph · Table · Charts · Cypher · Schema · Insights · Dashboards**.

The Charts tab plots whatever you have on screen - the last query result, or the nodes
/ relationships of the loaded graph - and exports the plotted rows as CSV. The Colours
panel recolours the graph and the charts and saves what you pick to a JSON file, so the
palette is still there the next time the app starts. The Dashboards tab keeps a whole
view - statement, parameters, chart settings, palette, notes - as one `:Dashboard` node,
and loads it back on any install that can read the database. Saving is opt-in
(`NEO4J_ALLOW_DASHBOARD_WRITES=true` **and** `NEO4J_READONLY=false`); reading a stored
dashboard needs neither switch, so a read-only deployment can still open a colleague's.

The two palettes stay separate on purpose: `theme.json` is *your* palette, the one that
survives a restart, while a dashboard's palette belongs to *that view*. Loading a dashboard
with "Restore colours" ticked makes its palette the active one for the session and leaves the
file alone; unticked, only the statement, parameters and chart settings move.

`make` works on Linux, macOS, WSL, Git-Bash and any machine where `make` is installed.
Every target is a one-line wrapper around the `python -m ...` commands shown here, so
nothing in this project depends on it.

### Optional: a demo graph

`scripts/seed_demo_graph.py` is the only write-capable script in the repo (it opens a
`WRITE_ACCESS` session). Point it at a **scratch** database:

```powershell
python scripts/seed_demo_graph.py --yes                    # make seed
python scripts/seed_demo_graph.py --yes --clean            # make seed-clean
```

It tags everything it creates with the label `Neo4jVizDemo`, so cleanup is exact.

### Optional: offline (air-gapped) rendering

The graph canvas embeds [vis-network](https://visjs.github.io/vis-network/). By default
the browser loads it from a CDN, which needs internet access **on the machine viewing the
app**. To render with no external requests at all, vendor the file once:

```powershell
python scripts/fetch_vis_assets.py          # make assets -> assets/vis-network/vis-network.min.js
```

The app uses the local copy as soon as `NEO4J_VIS_JS_PATH` points at it
(unset + a missing file = CDN, with a visible caption in the Graph tab).
See [assets/vis-network/README.md](assets/vis-network/README.md).

---

## 2. Configuration

Resolution order, everywhere: **environment variable ▸ `.streamlit/secrets.toml` ▸
built-in default**. A `.env` file (dev only) is loaded into the environment at startup,
so it sits in the same tier as real env vars; `NEO4J_DISABLE_DOTENV=true` skips it.
Secrets work as flat keys (`NEO4J_URI = "..."`) or as a `[neo4j]` table with lower-case
keys (`uri = "..."`) — see [.streamlit/secrets.toml.example](.streamlit/secrets.toml.example).

### Connection

| Variable | Default | Notes |
| --- | --- | --- |
| `NEO4J_URI` | `bolt://localhost:7687` | `bolt://`, `bolt+s://`, `neo4j+s://`, `neo4j+sso://`, `neo4j://` |
| `NEO4J_USER` | `neo4j` | |
| `NEO4J_PASSWORD` | *(empty)* | never logged, never written to disk, never in a download |
| `NEO4J_DATABASE` | *(home database)* | multi-database / Aura: set explicitly |
| `NEO4J_ENCRYPT` | `auto` | `auto` · `on` · `off` · `ssc` (self-signed); ignored for `+` schemes |
| `NEO4J_CA_CERT_FILE` | | path to a CA bundle for `neo4j+s://` / custom CAs |
| `NEO4J_IMPERSONATED_USER` | | Neo4j Enterprise fine-grained access |
| `NEO4J_CONNECTION_TIMEOUT_SECS` | `15` | |
| `NEO4J_CONNECTION_ACQUISITION_TIMEOUT_SECS` | `60` | pool checkout |
| `NEO4J_MAX_CONNECTION_POOL_SIZE` | `100` | |
| `NEO4J_MAX_CONNECTION_LIFETIME_SECS` | `3600` | |
| `NEO4J_LIVENESS_CHECK_TIMEOUT_SECS` | `30` | driver keepalive |
| `NEO4J_QUERY_TIMEOUT_SECS` | `30` | per-transaction `timeout=` on every statement |

### Safety and limits (the caps become `LIMIT`s and node budgets)

| Variable | Default | Effect |
| --- | --- | --- |
| `NEO4J_READONLY` | `true` | read-only mode: Cypher screening **and** a `READ_ACCESS` session |
| `NEO4J_ALLOW_BROWSER_CONFIG` | `true` | `false` hides the credential form: env/secrets only |
| `NEO4J_ALLOW_DASHBOARD_WRITES` | `false` | lets the Dashboards tab save and delete; a write, so `NEO4J_READONLY=false` is required as well. Reading stored dashboards needs neither |
| `NEO4J_MAX_GRAPH_NODES` | `300` | sample / search / expand node budget |
| `NEO4J_MAX_GRAPH_EDGES` | `800` | relationship budget |
| `NEO4J_DEFAULT_DEPTH` | `1` | neighbour expansion depth |
| `NEO4J_MAX_DEPTH` | `3` | hard ceiling on that depth |
| `NEO4J_MAX_QUERY_ROWS` | `1000` | rows consumed from any statement |
| `NEO4J_CANVAS_NODE_CAP` | `1200` | browser-side safety valve; overriddable in the UI |

### UI and rendering

| Variable | Default | Notes |
| --- | --- | --- |
| `NEO4J_APP_TITLE` | `Neo4j Graph Visualizer` | |
| `NEO4J_LOG_LEVEL` | `INFO` | |
| `NEO4J_VIS_JS_PATH` | *(unset)* | local `vis-network.min.js`; air-gapped rendering |
| `NEO4J_VIS_JS_URL` | unpkg 9.1.9 | CDN override for a private mirror |

Streamlit's own server settings live in [.streamlit/config.toml](.streamlit/config.toml)
(port `8501`, bound to `127.0.0.1`, dark theme) and every one of them is overridable with
`STREAMLIT_*` env vars — that is how the container binds `0.0.0.0` and how Kubernetes
serves under a path prefix. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

### Colours and the saved theme

| Variable | Default | Notes |
| --- | --- | --- |
| `NEO4J_THEME` | `default` | starting preset: `default` · `warm` · `cool` · `mono` · `colorblind`; only seeds a session that has nothing saved |
| `NEO4J_THEME_PATH` | `theme.json` in the working directory | where the **Colours** panel saves; must name a writable **file**, not a folder |

The panel writes plain JSON - per-label node colours, the chart palette, edge / highlight /
background colours, the heat-map ramp - and reads it back on start, so a palette survives
closing the app. A saved file wins over `NEO4J_THEME`. The file is git-ignored, holds
colours only (never a credential), and an unwritable path (read-only mount, missing
directory) degrades to a caption and a warning in the panel instead of breaking the app.
In containers it lives on a volume: `/data/theme.json` in Compose (named volume
`app-theme`) and in Kubernetes (an `emptyDir` in the base, a `PersistentVolumeClaim` in
the production overlay). See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## 3. Verifying a connection

```powershell
python scripts/smoke_connect.py --schema
# explicit overrides:
python scripts/smoke_connect.py --uri bolt://db.internal:7687 --user reader --password secret --schema
```

It prints the resolved (never the secret) configuration, the server version/edition,
labels, relationship types and counts, and an actionable hint on failure. Exit codes:
`0` connected, `1` connection/config error at runtime, `2` invalid configuration.
The same probe runs inside the app: **Test** in the sidebar.

Credentials for your database are yours: the app never persists them (they live in the
process environment and in the per-session widget state), `safe_summary()` is the only
thing that is rendered, and password fields are `type="password"`.

---

## 4. How it is put together

```
app/
  main.py            Streamlit entrypoint: page config, sidebar, tabs
  config.py          Settings: env > secrets > defaults, validation, driver kwargs
  state.py           the only writer of st.session_state (keys are prefixed nv_)
  core/              pure Python, no Streamlit, no driver  ->  offline unit tests
    graph.py         GraphData: nodes/edges, caps, merge, filters, CSV/JSON export
    safety.py        Cypher screening, identifier escaping, parameter sanitising
    render.py        vis-network HTML/JSON builder (no Python graph dependency)
    theme.py         label -> colour mapping, colour presets, the active theme
    prefs.py         the saved theme file: atomic write, tolerant read, path rules
    charts.py        rows -> tidy chart data (bar, scatter, heat, trend, histogram)
    dashboards.py    a saved view: shape, caps, secret screening, encode / decode
  db/                Neo4j-facing, returns dataclasses (no driver objects upstream)
    driver.py        driver registry, probe(), error classification -> hints
    schema.py        schema discovery for Neo4j 4.x / 5.x / Aura with graceful fallback
    queries.py       query builders for the Explorer and Cypher tabs (read-only)
    results.py       records/paths -> GraphData, table cell flattening
    dashboards.py    :Dashboard nodes - list, load, save, delete; writes need the flag
  ui/                Streamlit widgets, tabs, connection panel
    connection.py    sidebar connection panel: the only place credentials are typed
    explorer.py      Graph tab controls: search, expand, depth, filters, run
    graph_tab.py     Graph tab canvas, legend, node/edge inspector, export
    table_tab.py     Table tab: the last result as a table, plus CSV
    charts_tab.py    Charts tab: Altair specs over the result or the loaded graph
    cypher_tab.py    Cypher tab: statement + parameters, safety screen, result
    schema_tab.py    Schema tab: labels, types, indexes, constraints, sample
    insights_tab.py  Insights tab: counts, top labels, degrees, property stats
    dashboards_tab.py Dashboards tab: save the view, list, load, delete
    appearance.py    sidebar "Colours": presets, swatches, save / revert / reset
    widgets.py       shared cells: empty states, metric rows, download buttons
scripts/
  smoke_connect.py   connection + schema probe (exit code contract)
  seed_demo_graph.py demo graph for a scratch database (the only writer)
  fetch_vis_assets.py vendor vis-network for offline rendering
tests/               452 offline tests (no Neo4j, no network)
docker/  docker-compose.yml  k8s/  Makefile  docs/
```

Boundaries that keep the app testable: `core/` imports nothing from Streamlit, the driver,
Altair or pandas; `db/` hands plain dataclasses upward; `ui/` and `main.py` are the only
Streamlit importers; `ui/charts_tab.py` is the only Altair and pandas importer, so the
chart *shaping* in `core/charts.py` stays unit-testable with plain lists; `state.py` owns
session state. The suite runs with fakes in
[tests/conftest.py](tests/conftest.py) and drives the real page script through
Streamlit's `AppTest` in [tests/test_app.py](tests/test_app.py).

### Read-only, twice over

1. Every statement runs in a session with `default_access_mode=neo4j.READ_ACCESS`, so the
   server rejects writes for the whole transaction.
2. `core/safety.py` screens each statement first: multi-statement input, `CALL { ... }`
   sub-queries, write keywords (`CREATE`, `MERGE`, `DELETE`, `SET`, `REMOVE`, `DROP`,
   `LOAD CSV`, constraints/index drops, calls to write procedures such as
   `apoc.create.*`) — with string and comment masking so a quoted `'CREATE'` is not
   flagged, and an allow-list of read-only procedures (`db.*`, `apoc.meta.*`, ...).
   The Cypher tab states this contract in the UI and refuses to run what it rejects.

The caps in §2 bound every generated query, and truncated results say so in the UI
(`node cap 300`, `row cap 1000`, ...) instead of silently dropping data.

### The one deliberate write

Dashboards are the only thing this app writes, and only when you switch it on. A dashboard
is the smallest reproducible view - statement, parameters, chart settings, palette, notes -
stored as one `:Dashboard` node, keyed by a case-folded `key` with a uniqueness constraint,
and the JSON document in `d.document`. `db/dashboards.py` is the only module that issues a
write, and it opens a `WRITE_ACCESS` session only when `NEO4J_ALLOW_DASHBOARD_WRITES=true`
**and** `NEO4J_READONLY=false`; with either off, Save is greyed out and says which switch is
missing. Documents are screened for credentials before they are sent (a key named
`password`, a `NEO4J_*` setting, a `scheme://user:pass@host` string), and a document from a
newer app version is read with a caption, never an exception. Deleting is a single
`MATCH … DELETE`, and `:Dashboard` nodes are ordinary nodes: `MATCH (d:Dashboard) REMOVE d`
cleans them out.

---

## 5. Tests and quality gates

```powershell
python -m pytest -q                       # make test       (452 tests, offline)
python -m ruff check .                    # make lint
python -m ruff format --check .           # make fmt (check)
python -m compileall -q app scripts
```

No test needs a database, a network route, or a browser. Beyond the tabs, the suite
covers the theme file (atomic save, corrupt and oversized reads, path rules), the colour
mapping, the chart shaping (row caps, bucketing, aggregates), the dashboard document
(caps, secret screening, tolerant decode) and its Cypher (statements, parameters,
write access mode, refusal when the switch is off), the configuration contract
(29 env keys), and full page boots through `AppTest` - including drawing every chart kind,
saving a palette to disk, and loading a stored dashboard into the app. If your environment blocks pytest's default temp
directories, run:

```powershell
python -m pytest -q --basetemp="$env:TEMP\nv-tmp" -p no:cacheprovider
```

---

## 6. Docker

```powershell
docker build -f docker/Dockerfile -t neo4j-visualizer:0.1.0 .      # make docker-build
docker run --rm -p 8501:8501 `
  -v neo4j-visualizer-theme:/data `
  -e NEO4J_URI=bolt://host.docker.internal:7687 `
  -e NEO4J_USER=neo4j -e NEO4J_PASSWORD=... neo4j-visualizer:0.1.0
```

`/data` is the image's `NEO4J_THEME_PATH`: mount a volume there and the saved palette
outlives the container, leave it out and the app still runs, keeping colours for the
lifetime of the container only.

Non-root (uid/gid 10001), read-friendly defaults, and a `HEALTHCHECK` on
`/_stcore/health`. Compose covers three shapes (app only, app + Neo4j + seed, smoke
probe) — see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md):

```powershell
docker compose up -d                          # app only, existing Neo4j
docker compose --profile neo4j up -d          # + Neo4j 5 + demo seed
docker compose --profile tools run --rm smoke # connection check in-network
```

## 7. Kubernetes

```powershell
Copy-Item k8s/overlays/local/secret.env.example k8s/overlays/local/secret.env
notepad k8s/overlays/local/secret.env
kubectl kustomize k8s/overlays/local           # renders offline: check the data: blocks
kubectl apply -k k8s/overlays/local            # make k8s-apply-local
kubectl port-forward -n neo4j-visualizer svc/neo4j-visualizer 8501:8501
```

Kustomize `base` + `overlays/local` (kind/minikube/k3d) and `overlays/production`
(non-root, read-only root filesystem, `NetworkPolicy`, probes, ingress with sticky
sessions, replica count, and a `PersistentVolumeClaim` at `/data` for the saved palette).
The root filesystem is read-only, so every writable path is a volume: `/tmp`,
`/home/appuser/.streamlit` and `/data`. The image is byte-for-byte the one above.

`k8s/**/config.env` and `secret.env` are **`KEY=value`** files — kustomize's `envs:` loader
is a `.env` parser, so YAML-style `KEY: value` lines silently produce an empty ConfigMap and
the app starts on defaults. The production overlay also patches the probe paths to
`/neo4j/_stcore/health`, because Streamlit serves the health endpoint under
`STREAMLIT_SERVER_BASE_URL_PATH`.
Details, secret handling, probes and rollback: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## 8. More documentation

- [docs/PLAN.md](docs/PLAN.md) — the design plan, constraints, and the decisions behind them
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Docker, Compose, Kubernetes, ingress, secrets
- [docs/RUNBOOK.md](docs/RUNBOOK.md) — symptoms → causes → fixes, and the failure modes

## 9. Notes and limits

- The app is a **reader**. It never issues writes; the seed script is a separate CLI tool.
- Graph views are deliberately capped (browser rendering is the bottleneck, not Neo4j);
  use the Table/Insights tabs and your own Cypher for aggregate work.
- Charts are Altair/Vega-Lite specs drawn by Streamlit itself: no CDN and no browser-side
  download, and no extra plotting stack in the image (`altair` and `pandas` are declared
  in `requirements.txt`).
- Chart inputs are capped too (`5000` rows, `200` categories, `120` characters per cell):
  a chart is a picture of the result you already fetched, not a second analytics engine.
  The CSV export hands over the same shaped rows for heavier work.
- The saved palette is one small JSON file of hex values at `NEO4J_THEME_PATH`. It is
  git-ignored, never contains a credential, and a read-only location degrades to a
  warning in the panel. In containers, put it on a volume (§6, §7).
- The canvas needs the vis-network asset: CDN (default) or the vendored file for
  air-gapped use.
- Neo4j 4.x, 5.x, Aura and AuraDS are targeted; schema discovery degrades per capability
  and the Schema tab shows which probe failed.
