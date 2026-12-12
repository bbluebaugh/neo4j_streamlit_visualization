# Design Plan

The build plan behind this repo: what the app is, the constraints that shaped it, and the
exact module contracts every layer obeys. README.md is the user-facing manual; this is the
engineering contract.

## 1. Goal

A read-only Streamlit app for exploring a Neo4j graph: interactive canvas, table view,
ad-hoc Cypher, schema browser, quick insights. One codebase, three run modes - manual,
Docker/Compose, Kubernetes - with **one configuration contract** (env var ▸
`.streamlit/secrets.toml` ▸ default) and no deployment-specific code.

## 2. Constraints and the decisions they force

| Constraint | Decision |
| --- | --- |
| No outbound network in the build sandbox | Canvas = hand-built vis-network HTML embedded via `streamlit.components.v1.html`; **no** pyvis/plotly/ipywidgets. `scripts/fetch_vis_assets.py` vendors the JS for air-gapped use. |
| The app must never write | `NEO4J_READONLY=true` (default) ⇒ every session opens `neo4j.READ_ACCESS` **and** the Cypher screen refuses writes. Refusals are local (no server round-trip). One gated exception: storing a dashboard, which needs `NEO4J_ALLOW_DASHBOARD_WRITES=true` **and** `NEO4J_READONLY=false` (see the next row). |
| A dashboard is data, not configuration | The whole view (statement, parameters, chart settings, palette, notes) is one `:Dashboard` node, JSON in `d.document`, keyed by a case-folded `d.key` under a uniqueness constraint; the scalar fields exist for the list query only. `db/dashboards.py` is the only writer, opens `neo4j.WRITE_ACCESS`, and screens the document for credentials first. Reads work with both switches off, so a read-only install can open a colleague's dashboard. |
| A palette has two homes, and they answer different questions | `theme.json` answers "what do I work in?" and outlives the app; the `theme` block inside a dashboard answers "what did this view look like?" and travels with it. Loading a dashboard sets the active theme in the session and never writes the file, so opening someone else's dashboard cannot quietly replace your colours. |
| The browser is the bottleneck, not Neo4j | Every cap in `Settings` becomes a `LIMIT`/node budget: 300 nodes, 800 edges, depth ≤ 3, 1000 rows, 30 s query timeout, 1200 canvas nodes. |
| Credentials must never leak | The password is never rendered, logged, written to disk, included in a download, or returned by `safe_summary()`; it is hashed into `connection_key` only. |
| Offline unit tests | `core/` imports no Streamlit and no driver; `db/` returns plain dataclasses; only `ui/`, `state.py`, `main.py` touch Streamlit; `tests/test_app.py` is the only test module that imports it. |
| Driver objects must not live in session state | `DriverRegistry` keyed by `Settings.connection_key`; session state stores dataclasses and plain values only. `install_shutdown_hook()` closes drivers at exit. |
| One config contract everywhere | `Settings.resolve()` reads env, then `st.secrets` (flat `NEO4J_URI` **or** `[neo4j]` lower-case table), then defaults. `.env` is loaded into the env at startup (dev only, `NEO4J_DISABLE_DOTENV=true` skips it). Containers inject env vars; k8s uses a ConfigMap + Secret, both via `envFrom`. |

## 3. Layering

```
app/main.py ─ app/ui/* ─ app/state.py        (Streamlit only)
        │
app/db/  driver · schema · queries · results (the only neo4j driver importers)
        │
app/core/ graph · safety · theme · render    (pure Python)
        │
app/config.py                                (env ▸ secrets ▸ default)
```

Allowed imports point downward only. `core/` never imports `db/`, `db/` never imports
Streamlit, `state.py` is the sole writer of `st.session_state` (keys prefixed `nv_*`).

## 4. Module contracts

Names below are the public API; anything not listed is private. Signatures are stable -
the test suite and the UI are written against them.

### `app/config.py`

`Settings` (frozen dataclass, validated in `__post_init__`, raises `SettingsError` naming
the key): fields `uri, user, password, database, encrypt, ca_cert_file, impersonated_user,
connection_timeout_secs, connection_acquisition_timeout_secs, max_connection_pool_size,
max_connection_lifetime_secs, liveness_check_timeout_secs, query_timeout_secs, readonly,
allow_browser_config, max_graph_nodes, max_graph_edges, default_depth, max_depth,
max_query_rows, canvas_node_cap, app_title, log_level, vis_js_path, vis_js_url`.

| Member | Contract |
| --- | --- |
| `resolve(environ=None, secrets=None)` | The entry point: env ▸ secrets ▸ default. |
| `from_env(environ=None)` / `from_secrets(secrets=None)` | Single-layer constructors. |
| `driver_kwargs()` / `auth()` / `session_kwargs(database=None)` | Driver + session arguments. Secured schemes (`bolt+s`, `neo4j+s`, `neo4j+sso`) omit `encrypted`/`trusted_certificates`; `encrypt=auto` omits `encrypted`; `on→True`, `off→False`, `ssc→"ssc_only"`. |
| `connection_key` | sha256[:24] over uri/user/**password**/database/encrypt/ca/impersonated/readonly/connect-timeout; registry cache key; never exposes the secret. |
| `safe_summary()` | Ordered, secret-free dict (password appears only as `<set>` / `<NOT SET>`). |
| `replace_credentials(**changes)` / `with_database(db)` | Validated copies; unknown keys raise. |
| `scheme`, `uses_secured_scheme`, `encrypt_effective`, `database_label`, `server_description`, `vis_asset_label`, `vis_asset_source` | Derived views. |
| `ENCRYPTION_MODES = ("auto","on","off","ssc")` | `NEO4J_ENCRYPT` is a mode: `true` is rejected. |
| `parse_bool/parse_int/parse_float`, `load_dotenv_once()`, `streamlit_secrets()`, `ENV_KEYS` | Shared primitives. |

### `app/core/graph.py`

```python
MAX_PROPERTY_CHARS = 220
@dataclass Node: id: str; labels: list[str]; properties: dict[str, Any]
    .label -> primary label        .title -> human label (name/title/… → #id)
@dataclass Edge: id: str; start: str; end: str; type: str; properties: dict[str, Any]
@dataclass GraphData: nodes: list[Node]; edges: list[Edge]; truncated: bool; notes: list[str]
    add_node / add_edge (idempotent, per-instance indexes)   merge(other) -> GraphData
    get_node(id) · node_ids · degree(id) · neighbours(id) · isolated_nodes()
    filter_nodes(labels=None, types=None, min_degree=0) · subgraph(node_ids, depth=1)
    label_counts() · type_counts() · is_empty · node_count · edge_count
    to_nodes_json() · to_edges_json() · to_json() · to_csv_rows() -> (node_rows, edge_rows)
build_graph(node_rows, rel_rows, *, node_cap, edge_cap) -> GraphData   # native dicts only
coerce_property(value) -> str        # lists/maps flattened, truncated at MAX_PROPERTY_CHARS
```

Indexes are **per instance** (never class-level) - shared indexes merge graphs across tests.

### `app/core/safety.py`

```python
@dataclass(frozen=True) SafetyVerdict: allowed: bool; kind: str; reason: str;
                                       statement: str; suggestions: tuple[str, ...]
classify_statement(cypher) -> "read"|"write"|"procedure"|"schema"|"parameter"|"empty"|"multi"|"unknown"
is_read_only(cypher) -> bool
check_statement(cypher, *, readonly=True) -> SafetyVerdict
strip_comments(cypher) -> str        # string-aware: literals are masked, not removed
parameter_names(cypher) -> list[str]
READ_STARTERS · WRITE_KEYWORDS · PROCEDURE_ALLOWLIST · SCHEMA_STARTERS
refusal_message(verdict) -> str      # what the Cypher tab prints on refusal
```

Screen order: empty → multi-statement → `CALL {` (subquery) → procedure allow-list →
`WRITE_KEYWORDS` → starter in `READ_STARTERS`. `CREATE/DROP/MERGE/SET/DELETE/DETACH/LOAD
CSV/CALL apoc.create.*/dbms.*` are writes; `db.*` read procedures and `apoc.*` read calls
are allowed when `readonly=true`. `SET` inside a string literal never fires.

### `app/core/theme.py`

`PALETTE` (10 hex colours), `color_for_label(label)` (stable hash), `label_color_map(labels)`,
`EDGE_COLOR`, `HIGHLIGHT_COLOR`, `SELECTED_COLOR`, `badge(label) -> str`, `css() -> str`
(metric cards, legend, canvas shell), `truncate(text, limit=MAX_PROPERTY_CHARS)`.

### `app/core/render.py`

```python
@dataclass VisSource: kind: "cdn"|"local"; url: str; payload: str   # payload = inlined JS
vis_source_from(path: str, url: str) -> VisSource   # missing file ⇒ cdn, and say so
build_vis_datasets(nodes, edges) -> (nodes_js, edges_js)
graph_options(*, seeded_id=None, physics=True) -> str        # JSON literal
render_graph_html(nodes, edges, *, vis_source, seeded_id=None, height=…) -> str
build_canvas(graph, *, vis_source, selected_id=None, node_cap) -> CanvasSpec
    CanvasSpec: html, height, caption, node_count, edge_count, truncated, source_kind
render_legend(graph) -> str
escape(text) -> str
```

The emitted HTML is self-contained: `<script src=…>` for CDN, inlined `<script>` for local
mode; the caption states where the asset came from. Node ids stay strings (JS `Number`
precision on Neo4j ids).

### `app/db/driver.py`

```python
@dataclass ConnectionProbe: ok, message, hints: tuple[str, …], server_version, address,
                            edition, database, elapsed_ms, summary: dict[str, str]
probe(settings) -> ConnectionProbe            # opens and closes its own driver
class DriverRegistry: get(settings) -> Driver · close(key) · close_all()
install_shutdown_hook()                       # idempotent; closes on interpreter exit
classify_exception(exc) -> (category, hints)  # categories: unreachable · auth · tls ·
                                              # config · database · query · server · unknown
describe_error(exc) -> str                    # one-line, secret-free
safe_error_text(value, *, limit=240) -> str    # scrub_secrets · one line · capped
```

Hints must name the fix: auth ⇒ "check `NEO4J_USER`/`NEO4J_PASSWORD`"; tls ⇒ "`bolt+s://`
for a valid certificate, `bolt+ssc://` for self-signed"; database ⇒ "list
`show databases` and set `NEO4J_DATABASE`". Messages never echo the password.

`safe_error_text` is the boundary the scripts use when they print a driver's own words:
driver failures quote the connection string they used, so anything reaching a `print` goes
through the redactor first. CodeQL follows values out of a field named `password` and cannot
see through a function of ours, which is why `.github/codeql/models` declares this one
(see `.github/codeql/README.md`).

### `app/db/results.py`

```python
@dataclass QueryResult: columns, rows, elapsed_ms, counters: dict[str,int], summary,
                        truncated, record_count, notifications: list[str]
@dataclass NodeRecord(id, labels, properties) · RelationshipRecord(id, start, end, type,
                        properties) · PathRecord(nodes, relationships)
to_result(records, keys, *, elapsed_ms, counters, row_cap) -> QueryResult
coerce_value(value) -> Any          # Node/Relationship/Path/list/map → native
records_to_graph(records) -> (node_rows, rel_rows)
summarize_counters(counters) -> str
```

No `neo4j.graph` type may cross this boundary; pandas is not a dependency, rows are lists.

### `app/db/schema.py`

```python
@dataclass LabelInfo(label, count) · RelationshipTypeInfo(type, count)
@dataclass PropertyInfo(name, count, types: tuple[str, …])
@dataclass IndexInfo(name, labels, properties, type, unique, state)
@dataclass ConstraintInfo(name, labels, properties, type, schema)
@dataclass DatabaseInfo(name, addresses, default, current, home)
@dataclass SchemaSnapshot: labels · relationship_types · properties · indexes · constraints
                           · databases · node_count · relationship_count · failures: dict
read_schema(driver, settings) -> SchemaSnapshot
```

Each probe is capability-gated (4.4/4.5/5.x/5.20+, Aura): `CALL db.labels()` →
`SHOW LABELS` → `MATCH (n) RETURN DISTINCT labels(n)` fallback. A failing probe records
`failures["labels"] = "<one-line reason>"` and the Schema tab shows it; one broken probe
never empties the snapshot.

### `app/db/queries.py`

```python
node_sample_cypher(label=None, limit=None, skip=None) -> str
neighbourhood_cypher(ids, depth=1, types=None, node_cap=None) -> str
subgraph_around(node_ids, depth=1, *, node_cap, edge_cap, types=None) -> list[str]
relationship_sample_cypher(type=None, limit=None) -> str
property_values_cypher(label, property, limit=None) -> str
label_counts_cypher(label) -> str
insights_statements() -> dict[str, str]      # title → statement
top_relationships_cypher(limit=None) -> str
quote_identifier(name) -> str                # back-tick escaped, doubling inner back-ticks
label_matcher(labels) -> str
DEFAULT_PARAMETERS: dict[str, Any]
run_read_query(driver, settings, statement, parameters=None, *, timeout=None,
               row_cap=None) -> QueryResult  # READ_ACCESS + query timeout + notification capture
run_graph_query(driver, settings, statements, *, node_cap, edge_cap) -> GraphData
```

Generated Cypher is single-statement, uses `LIMIT` from the caps, and never embeds a raw
user string in an identifier position (identifiers go through `quote_identifier`).

### `app/state.py`

`init_state()` (idempotent) seeds every `nv_*` key; `key(name)`, `get(name, default)`,
`set_value(name, value)`, `pop(name)`, `swap(name, value)`, `clear(prefix)`. Constants
`KEY_SETTINGS, KEY_PROBE, KEY_SCHEMA, KEY_GRAPH, KEY_RESULT, KEY_TAB, KEY_LABEL,
KEY_SELECTED, KEY_QUERY_TEXT, KEY_PARAMETERS, KEY_HISTORY, KEY_DEPTH, KEY_TYPES,
KEY_DATABASE, KEY_ERRORS`; `MAX_HISTORY = 25`. Streamlit is imported at module level;
`init_state` re-reads `Settings.resolve()` so env/secrets changes apply on rerun, and
drops cached state when `connection_key` changes.

### `app/ui/*`

`connection.render_sidebar(st, store)`, `connection.status_badge(probe)`,
`explorer.render_explorer(st, store)`, `graph_tab.render(st, store)`,
`table_tab.render(st, store)`, `cypher_tab.render(st, store)`, `schema_tab.render(st, store)`,
`insights_tab.render(st, store)`, `charts_tab.render(st, store)`,
`appearance.render(st, store)`, `widgets.empty_state(st, title, hint)`,
`widgets.metric_row(st, items)`, `widgets.download_button(st, label, data, filename, mime)`.
Every tab module exposes exactly `render(st, store)`. Tab order:
**Graph · Table · Charts · Cypher · Schema · Insights**; the sidebar carries the connection
panel and a **Colours** expander. Credentials live **only** in the
sidebar, and only when `allow_browser_config` is true. `main.py` is `main()` +
`if __name__ == "__main__"`.

### `scripts/`

`smoke_connect.py` (exit 0 ok · 1 connect failure · 2 bad config; prints
`safe_summary()` then, with `--schema`, a schema digest; `--json` dumps that summary plus
the probe, so the output is safe to paste into a ticket; failures print one line through
`driver.safe_error_text`),
`seed_demo_graph.py` (`--yes` required to write, `--clean` removes the
`Neo4jVizDemo`-labelled graph, idempotent), `fetch_vis_assets.py`
(`--url`/`--out`, writes `assets/vis-network/vis-network.min.js`). Each script
bootstraps `sys.path`, then imports `app.*`.

## 5. Testing strategy

Offline: `tests/test_config.py`, `test_graph.py`, `test_safety.py`, `test_theme.py`,
`test_prefs.py`, `test_charts.py`, `test_render.py` (pure), `test_driver.py`,
`test_schema.py`, `test_queries.py`, `test_results.py` (fake driver/records, no socket),
`test_app.py` (the only module importing Streamlit; `AppTest.from_file("app/main.py")`).
No network, no database, no `tmp_path` in the project tree (pytest writes to
`.pytest-tmp/`, which is git-ignored). `NEO4J_DISABLE_DOTENV=1` in the autouse fixture
keeps a developer `.env` out of the suite, and theme tests point `NEO4J_THEME_PATH` at a
scratch directory so no test writes the repo-root `theme.json`.

Gate: `pytest` exits 0 (392 tests), `ruff check .` clean, `ruff format --check .` clean,
`python -m compileall -q app scripts` clean, `kubectl kustomize` renders all three
k8s layers.

## 6. Deployment contract

* **Docker** `docker/Dockerfile`: python:3.12-slim, non-root uid 10001, `ENTRYPOINT`
  `docker/entrypoint.sh` (optional Neo4j wait, then `streamlit run`), `HEALTHCHECK` on
  `/_stcore/health` (root base path, port 8501), `EXPOSE 8501`, no `.env`/secrets in the
  image (`.dockerignore` excludes them), `assets/vis-network/` copied when present.
* **Compose**: app + optional `neo4j` profile + one-shot `seed`/`smoke` services
  (see `docker-compose.yml`). The app service mounts named volume `app-theme` at `/data`,
  the image default for `NEO4J_THEME_PATH`.
* **Kubernetes** `k8s/base` + `overlays/{local,production}`: ConfigMap + Secret built from
  `envFrom` **`.env`-format files** (`KEY=value`), probes on `/_stcore/health`, replaced by
  `/neo4j/_stcore/health` in production (the base path makes the root path 404),
  non-root `readOnlyRootFilesystem` with volumes for `/tmp`, `/home/appuser/.streamlit` and
  `/data` (the saved palette: `emptyDir` in base/local, PVC `neo4j-visualizer-theme` in
  production), `sessionAffinity: ClientIP` (Streamlit keeps a WebSocket per pod), ingress
  with sticky cookie affinity, NetworkPolicy default-deny + egress to DNS and `7687`.

---

## 7. Phase 2 — charts and saved colours

The ask: visualisations beyond the graph (bar, scatter, heat map, …), user-customisable
colours for the graph **and** the charts, those colours persistent across restarts, and all
of it **without changing the underlying functionality**.

### Decisions taken before writing code

| # | Question | Decision | Why |
| --- | --- | --- | --- |
| 1 | Charting stack | **Altair / Vega-Lite via `st.altair_chart`** | Streamlit renders the spec itself: no CDN, no browser-side download, so it works in an air-gapped pod. Declarative specs suit the plain-row shaping in `core/`, and `altair`/`pandas` are already inside Streamlit's dependency set - now declared in `requirements.txt`. |
| 2 | Where colours persist | **`theme.json` in the working directory, git-ignored, path overridable by `NEO4J_THEME_PATH`** | Survives closing the app, diffable, copyable to another machine, and one file contract covers laptop, container volume and PVC. Storing colours in Neo4j would write to the user's graph - the app is a reader. |
| 3 | Where the UI goes | **new top-level Charts tab; colours in a sidebar "Colours" expander** | Purely additive: the five existing tabs, their widget keys and their behaviour are untouched. A chart mode inside the Graph tab would entangle two state machines. |
| 4 | What "heat map" means | **matrix of counts over any row field × any column field** (numeric axes banded) | The graph has no coordinates. A matrix over fields the user already has needs no PCA, no geo, and no extra query. |

### Steps, in the order taken

1. Probe the live database, read-only, to design charts against real material: labels,
   properties (`year`, `born`, `bornIn`, `rating`), relationship types and their counts.
2. `core/theme.py` - presets, hex validation, per-label overrides, and a module-level
   **active theme** that `color_for_label()`, `badge()`, `series_palette()` and
   `heat_colors()` all resolve through. One write repaints canvas, legend, badges, charts.
3. `core/prefs.py` - the theme file: path rules, tolerant read, **atomic** write
   (temp file + `os.replace` in the same directory), size cap, and a `ThemeStoreError`
   carrying a human message plus a hint that names `NEO4J_THEME_PATH`, `/data`, emptyDir/PVC.
4. `core/charts.py` - rows in, **tidy long-form rows** out (`category`/`value`/`series`,
   plus `row`/`col` for the matrix, `x`/`y` for the scatter) inside a frozen `ChartSpec`:
   field discovery, aggregates, five builders, heat matrix, CSV-shaped rows.
5. `core/render.py` - accept a `theme=` and read the active theme, so colours reach the
   vis-network canvas, the legend and the property badges.
6. `config.py` - `NEO4J_THEME_PATH` and `NEO4J_THEME` in the same env ▸ secrets ▸ default
   chain, validated (a directory is rejected by name), surfaced in `safe_summary()`.
7. `state.py` - `nv_theme`, `nv_theme_file`, `nv_theme_status`, `nv_theme_dirty`,
   `nv_chart_prefs`; `load_theme()` re-primes the active theme on every run.
8. `ui/charts_tab.py` - source → kind → fields → spec → `st.altair_chart`, with row/field
   metrics, explanatory notes, the shaped table, and a CSV export. The only Altair and
   pandas importer in the project.
9. `ui/appearance.py` - preset picker, palette name, per-label swatches, edge / hover /
   ring / selection / background, five series slots, heat ramp; **Save**, **Revert**,
   **Reset**, the resolved file path, and a `theme.json` download.
10. `main.py` - Charts inserted into the tab list, Colours mounted under the connection
    panel. Nothing else in `main()` moved.
11. Tests - `test_theme.py`, `test_prefs.py`, `test_charts.py`, config cases, and `AppTest`
    boots that draw all five chart kinds and save a palette to a scratch file.
12. Deployment sweep - `.env.example`, `.gitignore`, `requirements.txt`, Compose (named
    volume + env), Dockerfile (`/data`, owned by uid 10001), k8s config envs, base emptyDir,
    production PVC + volumes patch.
13. Docs - README, DEPLOYMENT, RUNBOOK, this section.

### The colour-state rule (the one subtle part)

Two owners: **the file** is the source of truth, **the session** holds unsaved edits.
`nv_theme_dirty` marks a session that is ahead of the file. Every rerun re-reads the file -
the active theme is module state shared by all sessions, so it must be re-primed, and a
hand-edited file should be picked up - but the file's palette is adopted **only while the
session is clean**. A preset switch or swatch edit sets dirty; Save, Revert and Reset clear
it. Without that flag, the per-rerun reload silently wipes unsaved edits and the preset
picker fires on every rerun (it compared against the file's theme, not the session's).

### Chart and colour caps

`MAX_CHART_ROWS = 5000`, `MAX_GROUPS = 200`, `MAX_FIELD_NAME = 80`,
`MAX_CELL_CHARS = 120`, `MAX_THEME_COLORS = 24`, `MAX_LABEL_OVERRIDES = 200`,
`MAX_LABEL_NAME = 64`, `MAX_THEME_FILE_BYTES = 256 KiB`; the panel shows 12 label swatches
and 5 palette slots. Every cap is announced in the chart notes, never applied silently.

### What did not move

`core/graph.py`, `db/`, the driver registry, the Cypher safety screen, the query caps, the
behaviour of the five original tabs, the configuration contract, and the three deployment
shapes. The Charts tab reads state the existing tabs already write and issues no queries of
its own; the colour panel writes one file.

### Verified against a running database

The phase was checked with the app's own `AppTest` boots and direct builder sweeps against
a live server (`Neo4j/2026.10.2`, database `neo4j`, read-only), not only against fixtures:

- boot probe connected in ~4.1 s; a 300-row Cypher run returned in ~4.2 s and the Charts
  tab drew from that result;
- Bar over labels, Trend over `Movie.year` (sum, 23 buckets), Distribution over
  `RATED.rating` (5 000 values, 12 bins, 0.5-5), Scatter over year x rating (500 points
  from 800 rows, cap announced), Heat map over `Genre` x `Movie.year` (11 rows x 8 bands,
  1 495 records) - every spec carried the notes the tab prints;
- the graph path (`MATCH (a)-[r]->(m)`) gave 74 nodes / 60 edges, `_degree` min 1 max 4,
  relationship rows keyed `_type` / `_from` / `_to` / `role`, `ACTED_IN` x 60;
- `Actor.born` is a Neo4j `DATE`, not a number, so a scatter on it returns "no numbers in
  this column" - the note, not a silent empty plot;
- the Colours panel's Save wrote `theme.json` in the project folder, the bytes read back
  identically (11 keys, no secret), and Reset deleted the file.

Two bugs needed a live run to surface, both in the Altair layer, both now tested:
`alt.Scale(colors=...)` (heat map, altair 5.5.0 has no such parameter) and
`alt.Legend(symbolColor=...)`, which only fires when a colour-by field has more than one
group - the per-kind tests drew every kind with the default fields and never built a
legend. `nv` sweeps every builder through `to_dict(validate=True)` for all five presets,
and `test_a_scatter_coloured_by_a_field_draws_its_legend` plus
`test_a_trend_split_by_a_series_field_draws_its_legend` keep the legend path in the suite.
