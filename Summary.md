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