Good news in what you just described: those `.tmpdir\PLAN.md.tmp` remnants are the write tool's temp-then-rename strategy dying on the share — diagnosis confirmed. Let me test your local-path idea: confined mode may allow platform temp areas.

Breakthrough: the sandbox grants **`%TEMP%\dsh-*`** — the `write` tool created a file there, and pwsh confined writes succeed inside its own redirected `%TEMP%`. Let me pin down one path writable by _both_ (so I can build with the file tools _and_ run pytest there):

Everything I need is writable: `C:\Users\Brian\AppData\Local\Temp\dsh-sy0zqJ\neo4j_visualization` works for **both** the file tools and pwsh (write/rename/delete), and python sees streamlit + neo4j. The path you suggested (`AppData\Local\dsh-acl-recovery`) is denied by the sandbox, so I'll build in the temp dir and hand you a single approved copy step to the share at the end. Starting the build.

Building now — Batch 1: project scaffolding + configuration layer.

Now the configuration module — the single mechanism that makes manual / Docker / K8s identical:

Batch 2 — the pure-Python core (graph model, read-only Cypher safety, theming):

Continuing the build. First a correctness fix in the graph model (the index must be per-instance, not a shared class attribute):

Batch 3 — Cypher safety screen and deterministic theming:

Batch 4 — the vis-network renderer (zero extra Python dependencies, offline-capable):

Batch 5 — driver lifecycle and record→graph normalisation:

Batch 6 — session state and the UI panels:

Config and query tests are green (38 passed). Now the remaining test modules — let me check the exact API surfaces first.

Now writing the remaining test modules:

Excellent signal — the AppTest harness works, and the smoke test caught a real startup crash. Fixing the app bugs it found:

Now the `None`-key sanitising bug in selection/expanded tracking:

Now the three over-strict test assertions (fresh fallback objects, canvas identity, canvas repair):

The deployment layer is now validated instead of assumed — and validation found two real bugs that would have bitten you on the first `kubectl apply`.

**Bug 1 — probes vs. base path.** I ran the app with `--server.baseUrlPath /neo4j` and probed it: `/neo4j/_stcore/health` → `200 ok`, `/_stcore/health` → **404**. Streamlit prefixes _every_ route, health included, and `k8s/overlays/production/config.env` serves under `/neo4j` — so the base probes (`/_stcore/health`) would have left the pod permanently unready and the rollout stalled. The production overlay now patches all three probe paths ([:64-72](<\\192.168.1.162\plex\AI\Agent Projects\neo4j_visualization\k8s\overlays\production\kustomization.yaml#L64-L72))); local, which has no base path, correctly keeps `/_stcore/health`.

**Bug 2 — the k8s env files were in the wrong syntax.** All six `config.env` / `secret.env.example` files used YAML `KEY: value`. Kustomize's `envs:` loader is a `.env` parser, so it rendered the ConfigMap as mangled single keys — `'NEO4J_URI: bolt://...': ""` — meaning the pod would start on **built-in defaults** with nothing visibly broken. Rewritten in `KEY=value` form. Two related fixes: production had `NEO4J_ENCRYPT: "true"`, which the resolver rejects (`must be one of ['auto','off','on','ssc']`) → `off` for in-cluster plain Bolt, with TLS variants documented; and `STREAMLIT_SERVER_ENABLE_CORS=false` is dropped, since Streamlit overrides that combination with a startup warning. The local overlay's demo credentials moved out of the ConfigMap into `secret.env`.

**Evidence** (`kubectl kustomize`, Docker Desktop's binary, no cluster needed): base / local / production all render at exit 0 — production emits 8 resources including the Ingress; ConfigMap `data:` carries 18–21 real keys; both Secrets decode to the intended `NEO4J_USER` / `NEO4J_PASSWORD` pairs; probe paths confirmed per overlay. Temp render artifacts and the temporary `secret.env` copies were removed. Gates re-run green: **207 tests, exit 0** · `ruff check` 0 · `ruff format --check` 0 (`38 files already formatted`) · `compileall` 0.

Docs updated to match reality: README.md §7 gained the offline-render step and the format rule; docs/DEPLOYMENT.md gained _Env file format (the #1 kustomize trap here)_ and _Serving under a path prefix_; docs/RUNBOOK.md §7 gained rows for the silent-empty-ConfigMap symptom, the invalid TLS mode, and the probe path; docs/PLAN.md §8–§10 record P7–P9 completion, the live-server check, and the new decisions.

The finished tree is on the share: **71 files copied, 0 failed** (36 dirs; `__pycache__`, `.git`, and the sandbox-locked pytest debris dirs excluded). Four artifacts from the earlier ACL diagnosis sit there and only you can remove them — the share's deny-`DC` ACE blocks rename/delete: `..probe.txt.47728.943a8bb0-….tmpdir`, `_probetest`, `.dsh-probe.txt`, `.dsh-probe-copy.txt`.

Your turn now, from `P:\AI\Agent Projects\neo4j_visualization`:

```powershell
python -m pip install -r requirements.txt -r requirements-dev.txt
Copy-Item .env.example .env      # set NEO4J_URI / USER / PASSWORD
python scripts/smoke_connect.py --schema
python -m streamlit run app/main.py
```

---

## Rebuild — 2026-11-29

The tree above was deleted from the local project directory except the top-level files
(`README.md`, `Summary.md`, `Makefile`, `docker-compose.yml`, `pyproject.toml`,
`requirements*.txt`, `.env.example`, `.streamlit/`, `.gitignore`, `.gitattributes`,
`.dockerignore`) and `docs/PLAN.md`. Those survivors are the contract; the rebuild
reproduced `app/`, `scripts/`, `tests/`, `docker/`, `k8s/`, `assets/`,
`docs/DEPLOYMENT.md` and `docs/RUNBOOK.md` against them, module for module, and re-ran every
gate. Figures on lines 39 and 43 describe the **earlier** tree (207 tests, 71 files); the
rebuilt tree is below.

Two real fixes came out of re-testing, not just transcription:

- **`app/ui/cypher_tab.py` — refusal ordering.** The stored refusal was rendered *before* the
  run block, so a write attempt showed its explanation only on the next rerun. The refusal is
  now rendered after the run, and `test_the_refusal_is_shown_to_the_user` (which failed on the
  first gate run) proves it appears on the click that caused it.
- **`app/state.py` — `init_state()` never set the seeded flag**, so every rerun re-seeded
  defaults over the user's edits. It now sets `KEY_SEEDED` and applies the sidebar overrides
  once.
- **`.dockerignore`** used `docker/`, which prunes the walk, so the later
  `!docker/entrypoint.sh` could never re-include the `ENTRYPOINT`. Now `docker/*` +
  `!docker/entrypoint.sh`.

Gates, rebuilt tree (74 files): **281 tests, exit 0** · `ruff check .` 0 ·
`ruff format --check .` 0 (`38 files already formatted`) · `python -m compileall -q app
scripts` 0 · `import app.main, app.state, app.ui.cypher_tab` 0 · `kubectl kustomize` exit 0
for `k8s/base` (184 lines), `k8s/overlays/local` (184), `k8s/overlays/production` (277, 8
resources with the Ingress + 2 NetworkPolicies).

The pytest invocation that survives a locked-down temp area, and the reason:
`python -m pytest -q --basetemp="$env:TEMP\nv-tmp" -p no:cacheprovider` — `.pytest-tmp/`,
`.nv-env-tmp/`, `pytest-cache-files-*/` and `.pytest_cache/` then never appear in the tree
(all four are git-ignored). The cosmetic `PermissionError [WinError 5] … tempfile._cleanup`
stderr after every python exit is the sandbox's temp-dir ACL, not a failure: exit codes were
checked at every step.

Connectivity is still yours to verify — no Neo4j credentials exist in this project by
design. The first command in the block above is the check.

---

## Phase 2 — charts and saved colours — 2026-12-05

Additive work on the running app: a **Charts** tab and a **Colours** panel, with the
palette persisted to a file. The Graph / Table / Cypher / Schema / Insights tabs, the
config chain, the caps, the Cypher safety screen and every deployment shape are unchanged;
the Charts tab issues no queries of its own, it charts what the other tabs already put in
session state.

Four design decisions, all taken deliberately:

| Question | Decision |
| --- | --- |
| Charting library | **Altair / Vega-Lite** via `st.altair_chart` (pinned `altair<6,>=4.0`), so charts are declarative, theme-colourable, and streamlit-native. |
| Where colours live | **`theme.json` next to the app**, git-ignored, path overridable by `NEO4J_THEME_PATH`; a volume is documented for every container shape. |
| Where the charts live | A **new top-level Charts tab**, third in the row. |
| What a heat map means | A **matrix of row-field × column-field counts**, not a projection. |

What you get: Bar, Scatter, Heat map, Trend and Distribution over a query result, over
graph nodes, or over graph relationships, each with field/aggregate/bins pickers, a
count table, and a CSV export of the plotted rows. Colours: five presets (default, warm,
cool, mono, colorblind), twelve label swatches, five chart-series slots, a heat ramp,
edge/hover/ring/selected/background swatches, and Save / Revert / Reset. Saved colours
survive a restart; the file never holds a secret.

Gates, current tree (**81 files**): **392 tests, exit 0** · `ruff check .` 0 ·
`ruff format --check .` 0 (`44 files already formatted`) · `compileall -q app scripts` 0 ·
`kubectl kustomize` exit 0 for `k8s/base` (191 lines), `k8s/overlays/local` (191),
`k8s/overlays/production` (300, with the `neo4j-visualizer-theme` PVC mounted at `/data`).
`ENV_KEYS` is 28 (`NEO4J_THEME_PATH`, `NEO4J_THEME` added).

Four real bugs, all found by running things, each with a test that fails without the fix:

- **Heat map crashed** — `alt.Scale(colors=[low, high])` does not exist in altair 5.5.0.
  A two-colour sequential ramp is `alt.Scale(type="linear", interpolate="rgb", range=[…])`.
- **Distribution drew nothing** — its Field picker offered every column, so it opened on a
  text column and the spec came back empty. It now offers the numeric columns (plus the
  named fallback) first.
- **Preset switch wiped unsaved edits** — the per-rerun theme reload reinstalled the file's
  theme every run, so the preset picker looped and swatch edits vanished. The session now
  carries a *dirty* flag: file wins while clean, session wins while edited, Save / Revert /
  Reset clear it.
- **Scatter and Trend with a colour-by field crashed** — `alt.Legend(symbolColor=…)` is
  not a Vega-Lite legend parameter; the legend is built only when a colour-by field has
  more than one group, which the per-kind tests did not reach. Now `symbolStrokeColor`,
  and `test_a_scatter_coloured_by_a_field_draws_its_legend` covers the path.

Against your live database (`neo4j://localhost:7687`, user `neo4j`, server
`Neo4j/2026.10.2`, database `neo4j`, read-only): the boot probe connected in ~4.1 s; a real
300-row query ran in ~4.2 s and the Charts tab drew from it; Bar over labels, Trend over
`Movie.year` (23 buckets, sum), Distribution over `RATED.rating` (5 000 values, 12 bins,
0.5–5), Scatter over year × rating (500 points, capped from 800), Heat map over
`Genre` × `Movie.year` (11 × 8 cells, 1 495 records) all built specs with the documented
notes; the graph path (`MATCH (a)-[r]->(m)`) yielded 74 nodes / 60 edges, `_degree`
min 1 max 4, and relationship rows carrying `_type` = `ACTED_IN`. `Actor.born` is a
Neo4j `DATE`, so a scatter on it correctly reports "no numbers" rather than plotting
anything. A `theme.json` written into this folder by the app's own Save round-tripped
identically, held 11 keys and no secret, and Reset deleted it.

Connectivity is no longer unverified: these are observed runs, not intent. The first
command in the block above remains the quickest check.

---

# Round 2 — the open issues and the scan warnings (12 Dec 2026)

Working branch `new-visualizations-patch` @ `7449c46`, in the order agreed after reading the
three open issues and the four check runs on `main`. Nothing is committed.

## 1. Issue #3 — "Bug: bar chart not displaying data" (fixed)

The bar chart was not lost, it was **silent**: an aggregate over a measure Neo4j does not
hand back as a number produced zero groups, and the tab said "Nothing to plot" with no
explanation. Probing the live database reproduced it - `sum`/`avg` over a numeric **string**
property, a `Decimal`, a `neo4j.time.Date`, and a node column all returned
`is_empty=true, groups=0` while `count` worked.

Fix in `app/core/charts.py` only (the shaping layer; no new field kinds, no UI dependency):

- `_as_number` reads what a cell really holds - real numbers, numeric strings, `Decimal`,
  and dates **measured by year** - and returns `None` for anything that is genuinely not a
  number (text, booleans, nodes, null). `_scalar` no longer coerces, so a string stays a
  string in a table cell.
- Every aggregate (`sum`, `avg`, `min`, `max`, `median`, `histogram`, scatter, trend, heat,
  `numeric_summary`) goes through it, so the picker's "number" fields are the measurable ones.
- When a measure really is text the caption says so and names the fields that are numbers,
  and a date measure announces that it is being counted by year. The aggregate picker
  narrows to `count` when nothing numeric exists.

Verified against the live Movies database: bar over `Genre` × `IN_GENRE` counts, bar over
`Movie.year` buckets, bar over a numeric-string property, and the "no numbers" caption for a
text measure - all observed runs, with the plotted row counts printed.

## 2. Scan and quality hygiene (partly done, one item blocked)

- **The two deprecation annotations are addressed.** The annotations GitHub gave on `main`
  were "Node.js 20 is deprecated … forced to run on Node.js 24" (from
  `actions/checkout@v4` / `github/codeql-action/upload-sarif@v3`) and "CodeQL Action v3 will
  be deprecated in December 2026". `.github/workflows/security-scan.yml` now runs
  `actions/checkout@v5`, `aquasecurity/trivy-action@0.36.0` and
  `github/codeql-action/upload-sarif@v4`; the new `.github/workflows/codeql.yml` pins the
  analysis to `codeql-action/init@v4` / `analyze@v4` with the job name the runner already
  reports (`Analyze (python)`), so the existing history carries over.
- **One-time admin step, needs your click:** GitHub keeps running the built-in
  *CodeQL with default configuration* until you switch the repository to **Code scanning →
  CodeQL with custom configuration** (Settings → Code security and analysis). After that the
  committed `codeql.yml` is what runs. There is no repo change that does it for you.
- **Repo hygiene:** `docs/Examples/Thumbs.db` (145 KiB of Windows thumbnail cache) is
  deleted and `Thumbs.db` is now ignored in `.gitignore`; the `tests/test_config.py` `.env`
  test no longer depends on the working directory (it pins `_project_root`), so the suite is
  green no matter where it is launched.
- **Not done, blocked on a token:** the real Trivy / CodeQL *alert* list. `GET
  /repos/…/code-scanning/alerts` and `/secret-scanning/alerts` answer **401** without
  authentication (every other endpoint used here is public). Set `DSH_GH_TOKEN` (a fine-grained
  PAT with *security events: read*, *contents: read*, *issues: read*) and say the word; the
  alerts will be pulled and fixed one per finding, in the layer each one lives in.

## 3. Issue #1 — "Save Dashboard to Database" (done)

A dashboard is the **smallest reproducible view**: statement, parameters, chart settings,
palette, notes, and the tab you were on. One `:Dashboard` node per dashboard, keyed by a
case-folded `d.key` under a uniqueness constraint, the whole view as JSON in `d.document`;
the scalar `name / kind / tab / query / notes / app / created_at / updated_at` exist only so
the list query is cheap.

Layer by layer, and nothing else touched:

- `app/core/dashboards.py` (new, pure Python) - the document's shape, caps (120-char name,
  20 000-char query, 100 dashboards, 256 KB document), secret screening (a key named
  `password`, a `NEO4J_*` setting, a `scheme://user:pass@host` string is refused), encode /
  decode that **never raises** (a foreign or newer document degrades with a caption), the
  human summary (`bar · avg of movies · 1 parameter(s)`) and `notes_for`, which splits what
  is *wrong* from what is merely *worth knowing*.
- `app/db/dashboards.py` (new) - the five statements, and the only write in the app:
  `MERGE` on save, `MATCH … DELETE` on delete, both in a `neo4j.WRITE_ACCESS` session and
  only when **`NEO4J_ALLOW_DASHBOARD_WRITES=true` and `NEO4J_READONLY=false`**. Reads need
  neither switch, so a read-only deployment opens a colleague's dashboard.
- `app/ui/dashboards_tab.py` (new) + one entry in `app/main.py` and `app/state.py` - save
  the current view, list what is stored, load one (statement, parameters, chart settings,
  palette, notes; colours are optional), delete. The Save button is greyed out and the tab
  names the switch that is missing. `app/config.py` gains `NEO4J_ALLOW_DASHBOARD_WRITES`
  (default **false**), documented in README, `.env.example`, `docker-compose.yml`,
  `k8s/**/config.env`, `docs/DEPLOYMENT.md`, `docs/RUNBOOK.md` and `docs/PLAN.md`.

## 4. Issue #2 — "Save theme to Dashboard" (done by construction)

The palette is part of the document (`theme` in the JSON: preset, edge colour, per-label
overrides), so a saved dashboard carries its colours and a saved dashboard *is* a storable
theme. Loading offers "Restore colours with the dashboard"; untick it and only the query and
chart settings move. `theme.json` stays as it was - the file remains the cross-restart
palette, the database is the per-view palette. Both branches are asserted: loading with the
box ticked brings the preset, edge colour, per-label node colours and the series ramp into the
session, and leaves `theme.json` unwritten; unticked, the status says the colours stayed as
they are.

## Gates, as observed

- `python -m pytest -q` → **453 passed**, 0 failed, 0 errored, offline (no database, no
  network); 20 new core tests for the document, 20 for the Cypher layer, 6 new page-level
  tests in `tests/test_app.py` that boot the real script through `AppTest`.
- `python -m ruff check .` → *All checks passed*; `python -m ruff format --check .` →
  *50 files already formatted*.
- Live run against `neo4j://localhost:7687` (user `neo4j`, database `neo4j`,
  `Neo4j/2026.10.2`): the constraint was created; a dashboard saved; saving it under a
  different case updated the **same** node (list count stayed 1); the list rendered
  `bar · avg of movies · 1 parameter(s)`; the load round-tripped statement, parameters,
  chart prefs, palette preset, notes and tab with **no** warnings; a read-only connection
  read the list fine and refused the write with a message that names no secret; turning
  `NEO4J_ALLOW_DASHBOARD_WRITES` back to `false` refused it too; delete removed the node and
  the count went to **0** - the database is back as it was, plus the
  `nv_dashboard_key_unique` constraint, which is idempotent.

Not run (and not claimed): `docker build`, `docker compose up`, `kubectl apply`, `git commit`,
`git push`. Say the word for any of them.