# Runbook

Symptom → cause → fix. Every command is runnable as written from the repository root in
PowerShell; the `python -m` form works everywhere `streamlit`/`pytest`/`ruff` are not on
`PATH`.

## 0. First 60 seconds

```powershell
python scripts/smoke_connect.py --schema      # can this machine reach Neo4j? (exit 0/1/2)
Invoke-WebRequest http://127.0.0.1:8501/_stcore/health   # is the web server up? ("ok")
python -m streamlit run app/main.py           # start the app if it is not running
```

The two checks are independent **on purpose**: the health route answers `ok` even when
Neo4j is down, and the app shows a red banner instead of dying. A pod that restarts because
the database is offline is a worse outage than a banner.

Exit codes of `scripts/smoke_connect.py`: `0` connected, `1` connection/runtime failure,
`2` invalid configuration (a `SettingsError`, e.g. a non-numeric cap).

---

## 1. The banner says "Not connected"

The probe classifies the failure and prints hints. The category is the useful part:

| Category | Meaning | Fix |
| --- | --- | --- |
| `unreachable` | nothing answered on that address/port | check `NEO4J_URI` host + Bolt port (7687); from a container use `bolt://host.docker.internal:7687`; `Test-NetConnection <host> -Port 7687` |
| `auth` | credentials rejected | check `NEO4J_USER` / `NEO4J_PASSWORD`; Aura needs `neo4j+s://` and its own credentials; Neo4j 5 forces a password change on first login |
| `tls` | certificate/handshake | `bolt+s://` for a CA-signed cert, `bolt+ssc://` for self-signed, `NEO4J_CA_CERT_FILE` for a private CA |
| `config` | a setting value is unusable | scheme (`bolt://`, `neo4j://`, `bolt+s://`, `bolt+ssc://`), CA path, numeric limits; `smoke_connect.py` prints the resolved config |
| `database` | `NEO4J_DATABASE` does not exist there | `SHOW DATABASES`, then set the name — or leave it empty for the user's home database |
| `query` | Cypher/procedure rejected | syntax, parameters, or a procedure this edition lacks (APOC/GDS are optional) |
| `server` | the database dropped/refused the request | memory settings, cluster state, roles; prefer `neo4j+s://`/`neo4j://` routing over a single `bolt://` member |
| `unknown` | unclassified driver failure | the message is the start; Neo4j's `logs/debug.log` has the detail |

**The banner never shows a password.** `safe_summary()` is what is rendered, and
`describe_error()` scrubs secrets from driver messages, so a failure text containing
`password='…'` is sanitised before it reaches the page.

After fixing a setting: **Test** in the sidebar re-probes without a restart. A new
credential pair opens a new pooled driver (the registry is keyed by the full connection
identity), so you do not need to restart the app.

---

## 2. Configuration not taking effect

| Symptom | Cause | Fix |
| --- | --- | --- |
| `.env` ignored | started from another working directory, or `NEO4J_DISABLE_DOTENV` is set | run from the repo root; `Remove-Item Env:NEO4J_DISABLE_DOTENV` |
| `.env` value loses to a shell value | by design: `load_dotenv(override=False)` | `$env:NEO4J_URI = "..."` wins; edit or clear the real env var |
| `secrets.toml` ignored | it must be `.streamlit/secrets.toml` **in the working directory** | `Copy-Item .streamlit/secrets.toml.example .streamlit/secrets.toml` |
| `SettingsError: NEO4J_ENCRYPT must be one of auto, on, off, ssc` (names the key) | `true`/`false` is not a mode | `NEO4J_ENCRYPT=on`, or drop it for `bolt+s://` / `bolt+ssc://`, which carry TLS in the scheme |
| A number is rejected | caps are bounded (`NEO4J_MAX_DEPTH` ≤ 5 by the builder, depth default ≤ max) | see the table in README §2; `NEO4J_DEFAULT_DEPTH` must be ≤ `NEO4J_MAX_DEPTH` |
| Writes are refused and you meant them | `NEO4J_READONLY=true` (default) | `NEO4J_READONLY=false` — the app then warns in the banner. Keep it `true` for a shared/Aura database |
| Save is greyed out on the Dashboards tab | dashboard writing is opt-in: `NEO4J_ALLOW_DASHBOARD_WRITES` defaults to `false`, and `NEO4J_READONLY=true` blocks it too | set **both** (`NEO4J_ALLOW_DASHBOARD_WRITES=true`, `NEO4J_READONLY=false`) on your own database. The tab names the missing switch, and loading a stored dashboard works with both off |

---

## 3. Docker

| Symptom | Cause | Fix |
| --- | --- | --- |
| `unreachable` inside the container, fine on the host | Linux has no `host.docker.internal` | `--add-host=host.docker.internal:host-gateway` (Compose adds it) |
| `address already in use` | 8501 taken | Compose: `-e APP_PORT=8590` (`${APP_PORT:-8501}:8501`); `docker run -p 8590:8501` |
| Container `healthy`, banner red | intended: health = web server | probe the database with `docker compose --profile tools run --rm smoke` |
| Container restarts at ~90 s with a failing healthcheck | `NEO4J_URI` unreachable **and** `NEO4J_WAIT=true` with a short `NEO4J_WAIT_SECS` | the entrypoint starts anyway after the wait; check `docker logs neo4j-visualizer` for the `[entrypoint]` line |
| Healthcheck 404 | `STREAMLIT_SERVER_BASE_URL_PATH` set, probe path not adjusted | the image healthcheck follows that variable; if you set it, do so as an env var (not a flag) |
| Graph area empty on an offline network | the browser is loading vis-network from the CDN | vendor **before** `docker build`: `python scripts/fetch_vis_assets.py`; the footer must read `local: …` |
| `exec format` / permission denied on the entrypoint | file mode lost (a Windows checkout without `core.fileMode`) | the Dockerfile runs `chmod 0755 ./docker/entrypoint.sh` at build time |
| `psql`-style "file exists" on `docker build` | build context from the wrong directory | `docker build -f docker/Dockerfile -t neo4j-visualizer:0.1.0 .` from the repo root |

---

## 4. Kubernetes

```powershell
kubectl -n neo4j-visualizer get pods -l app.kubernetes.io/name=neo4j-visualizer
kubectl -n neo4j-visualizer describe pod <pod>          # events, probe failures
kubectl -n neo4j-visualizer logs <pod> --previous       # the entrypoint + Streamlit log
```

| Symptom | Cause | Fix |
| --- | --- | --- |
| All pods `Running` but every setting is a default | `config.env` written as YAML (`KEY: value`), so the ConfigMap `data:` is empty | kustomize `envs:` files are `KEY=value`; check `kubectl -n neo4j-visualizer get cm -o yaml` |
| Pod uses the base config, not the overlay's | the overlay sets `behavior: create` (merge) and you expected replacement, or you edited `k8s/base/config.env` | both overlays ship `behavior: replace` and a **complete** file; edit the overlay's file |
| Old credentials after `kubectl apply` | the Secret was created out of band and kustomize also generates one | keep one owner: delete the `secretGenerator` from the overlay (see `secret.env.example`) |
| `ImagePullBackOff` (local cluster) | image never loaded onto the node | `kind load docker-image neo4j-visualizer:0.1.0 --name kind` (`make k8s-build`); the local overlay uses `imagePullPolicy: IfNotPresent` |
| Restarts, events show `Readiness probe failed: 404` | probe path vs base path | base overlay probes `/_stcore/health`; production probes `/neo4j/_stcore/health` because `STREAMLIT_SERVER_BASE_URL_PATH=/neo4j` |
| `CreateContainerConfigError` | missing Secret | `kubectl -n neo4j-visualizer get secret neo4j-visualizer-secrets` |
| Pod `Pending`, `violates PodSecurity "restricted"` | image/manifest uid or securityContext | the base sets `runAsNonRoot`, uid/gid `10001`, `seccompProfile: RuntimeDefault`, drops all capabilities; do not override them |
| Pod `Pending` on a single-node cluster | hard spread constraint | production uses `whenUnsatisfiable: ScheduleAnyway`; replicas 2 on one node is fine |
| DNS failures, `unreachable` for a name-based URI | `NetworkPolicy` blocking DNS | the production policy allows egress 53 UDP/TCP to `kube-system`; check the namespace label `kubernetes.io/metadata.name` |
| 7687 timeouts | egress CIDR too narrow | widen `networkpolicy.yaml` port-7687 `ipBlock` to your database network |
| 502 / `Websocket connection failed` | proxy missing HTTP/1.1 upgrade | keep `nginx.ingress.kubernetes.io/proxy-http-version: "1.1"` and the 3600 s timeouts |
| Session resets on every click | client hops pods | Service `sessionAffinity: ClientIP` **and** the ingress cookie affinity both matter |
| 404 on `/neo4j/_stcore/health` from the ingress | path and base path disagree | ingress `path: /neo4j` with **no** `rewrite-target`, app `STREAMLIT_SERVER_BASE_URL_PATH=/neo4j` |
| Config change ignored | ConfigMap updated, pod not rolled | generated names carry a hash, so `kubectl apply -k` rolls automatically; `kubectl -n neo4j-visualizer rollout status deployment/neo4j-visualizer` |

---

## 5. Graph canvas and rendering

| Symptom | Cause | Fix |
| --- | --- | --- |
| Blank canvas, footer says `CDN https://unpkg.com/…` | browser has no CDN access | `python scripts/fetch_vis_assets.py` and set `NEO4J_VIS_JS_PATH` (the image sets it already) |
| Footer says the local file, canvas still blank | the file is not in the image | vendor **before** `docker build`; the asset is git-ignored, so a clone does not contain it |
| `… node cap 1200 …` notice | the canvas cap tripped | the notice names `NEO4J_CANVAS_NODE_CAP`; raise it deliberately (browsers slow down well before 5 000 nodes) |
| `truncated` notes on a sample/search | the 300-node / 800-edge / 1 000-row caps | raise `NEO4J_MAX_GRAPH_NODES`/`_EDGES`/`NEO4J_MAX_QUERY_ROWS`, or narrow the filter — the app never drops data silently |
| Depth control stops at 3 | `NEO4J_MAX_DEPTH=3` (default) | raise it (the query builder caps at 5); depth 3 on a connected graph is already large |
| Colours change between pages? | they do not: label→colour is deterministic | the legend maps each label to its palette colour; unlabelled nodes use `"(unlabelled)"` |

---

## 6. Cypher tab

| Symptom | Cause | Fix |
| --- | --- | --- |
| `**Refused before sending:** …` (shown as an error) | the statement contains a write keyword, a `CALL { … }` sub-query, multiple statements, or a write procedure | the refusal names the keyword. This is screening **before** the driver; the sentence lists read-only alternatives |
| Refused and you meant a write | `NEO4J_READONLY=true` | set it `false`; then the server also enforces it, so `ForbiddenOnReadOnlyDatabase` disappears |
| `Forbidden` from the server on a plain read | `READ_ACCESS` session + a write slipped past screening, or the user's role lacks the grant | check the role with `SHOW PRIVILEGES` |
| Parameters error (`Expecting value: line 2 column 1 …`) | the parameters box is not valid JSON | it is strict JSON: no trailing commas, double quotes, no `$` prefixes on keys |
| `no test server is listening` in a test | expected: the suite patches the driver open | — |
| Query "did nothing" | the statement returned 0 rows | the table pane says so; check the caps and the filters |

Screening masks strings, line comments, and block comments, so `RETURN 'CREATE'` and
`// DROP` are not flagged, and read procedures (`db.*`, `apoc.meta.*`, `gds.stream.*`, …) are
allowed by name.

---

## 7. Explorer, Schema, Insights tabs

| Symptom | Cause | Fix |
| --- | --- | --- |
| Label dropdown shows only `(any label)` | schema discovery returned nothing (empty database, restricted user, `schema` read denied) | check the sidebar schema block for a warning, then `smoke_connect.py --schema` |
| Schema block shows a fallback note | Neo4j 4.x vs 5.x vs Aura differ; the loader degrades | the note names which route was used; a `query` category means the procedure is absent in this edition |
| Insights list has fewer entries than documented | an optional procedure is missing (APOC/GDS) | the tab lists what it can run; a missing one is greyed with its reason |
| A generated query is refused by the server | the label/type contains characters needing backticks | the builders quote identifiers (`app/db/queries.py`); if you edited the Cypher by hand, quote it yourself |

---

## 8. Charts and the saved palette

| Symptom | Cause | Fix |
| --- | --- | --- |
| Charts tab says there is nothing to plot | the tab charts what is already on screen: the last query result, or the loaded graph | run a query, or load a graph on the Graph tab, then choose **Query result** / **Graph nodes** / **Graph relationships** |
| A chart area is blank, with a caption under the controls | the field picked has no values, or no numbers where numbers are required (Distribution, Trend) | pick another field; the caption names the one it rejected |
| Scatter or Trend shows no chart | they need an **x** and a **y** | fill both pickers; colour and series stay optional |
| Long text collapses into one bar | cell values are truncated at 120 characters, and only the top 200 categories are kept | aggregate in Cypher (`count`, `collect`, `apoc`) and chart the summary, then export the CSV |
| Fewer categories than the data has | the axis cap folds the remainder into `(other)`, and the note under the chart says which axis was bucketed | by design; tighten the query filters if you need the tail |
| The heat map is mostly `(other)` | both axes are bucketed independently, and a numeric axis is banded into ranges | pick lower-cardinality fields, or filter the rows first |
| Colours do not survive a restart | the theme file is not writable, the container has no volume at `/data`, or the app was started from a different working directory | the panel prints the path under the buttons. Compose: `app-theme` volume; k8s base/local: `emptyDir` (pod lifetime only); production: the PVC. Locally `theme.json` sits next to the app |
| "Saved …" appears, the file never changes | `NEO4J_THEME_PATH` points elsewhere (or at a directory, which startup rejects) | read the `Theme file:` caption, or the `Theme file` line in `scripts/smoke_connect.py` output |
| A preset repaints, then reverts on the next start | the edit was never written; on start the file wins | press **Save**. Unsaved edits survive reruns, not restarts |
| Everything is one colour | the series palette slots were all set to the same hex | **Reset** restores the preset colours, then re-pick |
| Charts render as text, not a plot | Altair/Vega-Lite is missing from the interpreter running the app | `python -m pip install -r requirements.txt`; the image installs it, so this means a hand-built venv |

The saved file is plain JSON of hex values: open it, diff it, copy it to another machine.
Nothing in it is secret, so pasting it into an issue is safe — unlike the connection panel.

---

## 9. Test suite in a locked-down environment

```powershell
python -m pytest -q --basetemp="$env:TEMP\nv-tmp" -p no:cacheprovider
```

- `PermissionError [WinError 5]` on a temp directory from pytest's own cleanup is a sandbox
  artifact: exit codes are unaffected, and `--basetemp` moves the work off the default tree.
- `--basetemp` and `-p no:cacheprovider` keep `.pytest-tmp/`, `.nv-env-tmp/`,
  `pytest-cache-files-*/`, and `.pytest_cache/` out of the working tree; all four are
  git-ignored, so a run never leaves the repository dirty.
- `PermissionError [Errno 13]` from `AppTest.from_string`/`from_function` is Streamlit
  writing a temp script: `tests/test_app.py` uses `AppTest.from_file` on `app/main.py`, which
  is why the suite survives a confined filesystem.
- A test that passes in the IDE and fails in CI is almost always an inherited env var:
  `tests/conftest.py` deletes every `NEO4J_*` key (autouse fixture) and sets
  `NEO4J_DISABLE_DOTENV=1`, so a developer `.env` cannot leak into the suite.

---

## 10. Making the app talk

```powershell
$env:NEO4J_LOG_LEVEL = "DEBUG"
$env:STREAMLIT_SERVER_RUN_ON_SAVE = "true"
python -m streamlit run app/main.py
```

Driver logs go to the console; in a container, `docker compose logs -f app` and
`kubectl -n neo4j-visualizer logs -f deploy/neo4j-visualizer`. `NEO4J_LOG_LEVEL` is the app
logger; the driver's own verbosity is a `neo4j` module logger you can raise in the same
logger config.

## 11. Escalation checklist

1. `smoke_connect.py --schema` output — paste the **category** line, never the password.
2. `python scripts/smoke_connect.py --uri … --user … --password …` from the failing host
   reproduces the problem outside the app.
3. App footer: version, caps, and the vis-network source (the last line of the page).
4. Sidebar connection block: `safe_summary()` — URI, user, database, encryption mode, caps,
   with `Password: <set>` / `<NOT SET>`.
5. Deployment shape: which overlay/Compose profile, and the ConfigMap `data:` block
   (`kubectl -n neo4j-visualizer get cm -o yaml`), with the Secret value redacted.
