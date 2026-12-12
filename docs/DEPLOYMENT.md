# Deployment

Three shapes, one contract. A laptop `streamlit run`, a Docker container, and a Kubernetes
Deployment all read the **same environment variables**; nothing about the app is
deployment-specific except which process starts it.

| Shape | Start command | Config source | Health route |
| --- | --- | --- | --- |
| Manual | `streamlit run app/main.py` | env vars, `secrets.toml`, `.env` | `http://127.0.0.1:8501/_stcore/health` |
| Compose | `docker compose up -d` | `.env` + `x-app-env` in [docker-compose.yml](../docker-compose.yml) | container port `8501`, `/_stcore/health` |
| Kubernetes (base) | `docker/entrypoint.sh` | ConfigMap + Secret via `envFrom` | `/_stcore/health` on `8501` |
| Kubernetes (production) | same | same, plus `STREAMLIT_SERVER_BASE_URL_PATH=/neo4j` | **`/neo4j/_stcore/health`** |

Every `make` target has a direct equivalent; this file lists both, PowerShell-first.

---

## 1. The configuration contract

Resolution order, first hit wins: **environment variable ▸ `.streamlit/secrets.toml` ▸
built-in default**. A `.env` file in the working directory is loaded into the process
environment on first use (`override=False`, so a real env var always wins). Set
`NEO4J_DISABLE_DOTENV=true` to skip it — that is what the test suite does.

`secrets.toml` accepts either a flat block (`NEO4J_URI = "bolt://..."`) or a `[neo4j]`
section with lower-case keys (`uri = "bolt://..."`); see
[.streamlit/secrets.toml.example](../.streamlit/secrets.toml.example).

The full variable list is §2 of [README.md](../README.md). Four rules that matter for
deployment:

- **Secrets never enter the image.** `.dockerignore` excludes `.env`, `.env.*`, and
  `.streamlit/secrets.toml`. In Kubernetes, credentials live in a Secret rendered into
  `envFrom`; the ConfigMap holds only non-secret settings.
- **`NEO4J_ENCRYPT` is a mode**, one of `auto | on | off | ssc`. `true`/`false` is rejected
  with a message naming the key. It is ignored for the `+s`/`+ssc` schemes (`bolt+s`,
  `bolt+ssc`, `neo4j+s`, `neo4j+sso`), which carry their own TLS semantics.
- **`NEO4J_READONLY=true` is the default** and is enforced twice: keyword screening plus a
  `READ_ACCESS` session. Turning it off is the only way to let writes through, and the app
  prints a warning banner when you do.
- **Storing a dashboard needs a second, explicit switch.** `NEO4J_ALLOW_DASHBOARD_WRITES`
  (default `false`) is what lets the Dashboards tab `MERGE` a `:Dashboard` node, and even
  then only when `NEO4J_READONLY=false` as well. Reads of stored dashboards are unaffected,
  so a shared deployment can stay `READONLY=true` and still open dashboards a colleague
  saved. A dashboard document is screened for credentials on the way in: a key named
  `password`, a `NEO4J_*` setting, or a `scheme://user:pass@host` string is refused.
- **The saved colour palette needs exactly one writable path.** `NEO4J_THEME_PATH`
  (default: `theme.json` in the working directory) is the only file the app ever writes,
  and it holds hex colours - never a credential. The container image runs with a read-only
  root filesystem, so it writes to `/data` there: mount a volume at `/data` (Compose names
  one for you; the Kubernetes production overlay ships a claim). Without a mount the app
  still runs, it just forgets the palette when the container goes away.

---

## 2. Manual run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-dev.txt   # make install

Copy-Item .env.example .env
notepad .env                       # NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD

python scripts/smoke_connect.py --schema                            # make smoke
python -m streamlit run app/main.py                                 # make run
```

`streamlit run app/main.py` and `python -m streamlit run app/main.py` are equivalent; use
`python -m` whenever `streamlit` is not on `PATH` (a user-site install on Windows is a
common case). The browser opens <http://127.0.0.1:8501>.

Saving colours in the sidebar **Colours** panel writes `theme.json` next to the app
(git-ignored, and Streamlit re-reads it on the next start). Point `NEO4J_THEME_PATH`
somewhere else - a per-profile file, a roaming folder - to keep palettes per environment;
`NEO4J_THEME=default|warm|cool|mono|colorblind` only seeds a session with nothing saved.

Server overrides, without touching `.streamlit/config.toml`:

```powershell
$env:STREAMLIT_SERVER_PORT = "8080"
$env:STREAMLIT_SERVER_ADDRESS = "0.0.0.0"     # reachable from the LAN
$env:STREAMLIT_SERVER_HEADLESS = "true"
python -m streamlit run app/main.py
```

Verify the web server independently of Neo4j:

```powershell
Invoke-WebRequest http://127.0.0.1:8501/_stcore/health | Select-Object -Expand Content   # ok
```

Offline rendering (no browser-side internet):

```powershell
python scripts/fetch_vis_assets.py          # make assets  -> assets/vis-network/vis-network.min.js
$env:NEO4J_VIS_JS_PATH = "assets/vis-network/vis-network.min.js"
```

The app footer names the source in use: `local: ...` or `CDN https://unpkg.com/...`.

---

## 3. Docker

**Vendor first if the target has no egress.** `docker/Dockerfile` copies `assets/` as
found; the vendored `vis-network.min.js` is a git-ignored build artifact, so `make assets`
before `docker build` is what makes the image self-sufficient.

```powershell
python scripts/fetch_vis_assets.py
docker build -f docker/Dockerfile -t neo4j-visualizer:0.1.0 .        # make docker-build
```

Run against a Neo4j on the same host:

```powershell
docker run --rm -p 8501:8501 `
  -e NEO4J_URI=bolt://host.docker.internal:7687 `
  -e NEO4J_USER=neo4j -e NEO4J_PASSWORD=... `
  neo4j-visualizer:0.1.0

Invoke-WebRequest http://127.0.0.1:8501/_stcore/health
```

`host.docker.internal` resolves on Docker Desktop (Windows/macOS). On Linux, add
`--add-host=host.docker.internal:host-gateway` (Compose does this for you).

Image facts: `python:3.12-slim`, uid/gid **10001** non-root, `EXPOSE 8501`,
`ENTRYPOINT ["./docker/entrypoint.sh"]`, `HEALTHCHECK` on `/_stcore/health` (it follows
`STREAMLIT_SERVER_BASE_URL_PATH` when set). The default `NEO4J_VIS_JS_PATH` points inside
the image, so a vendored build renders offline with no extra flags.

### `docker/entrypoint.sh`

| Variable | Default | Effect |
| --- | --- | --- |
| `NEO4J_WAIT` | `false` | `true` polls Neo4j with `scripts/smoke_connect.py` before starting |
| `NEO4J_WAIT_SECS` | `60` | how long to poll; on expiry the app starts anyway |
| `APP_ENTRYPOINT` | *(unset)* | replaces the Streamlit command (a shell, a migration, a seed) |
| `STREAMLIT_SERVER_PORT` / `_ADDRESS` / `_HEADLESS` | `8501` / `0.0.0.0` / `true` | passed as flags |
| `STREAMLIT_BROWSER_GATHER_USAGE_STATS` | `false` | passed as a flag |

Waiting is never fatal: a Neo4j that is down leaves a **running** web server showing its
own connection banner, which is what Kubernetes probes want and what makes `kubectl logs`
useful.

### Compose

```powershell
Copy-Item .env.example .env; notepad .env
docker compose up -d                              # make docker-up        app only
docker compose --profile neo4j up -d              # make docker-neo4j     app + Neo4j 5 + seed
docker compose --profile tools run --rm smoke     # make docker-smoke     probe from in-network
docker compose logs -f app                        # make docker-logs
docker compose --profile neo4j --profile tools down   # make docker-down  keeps the volume
```

`x-app-env` maps `.env` values into the app with sane defaults
(`NEO4J_URI=bolt://neo4j:7687`, `NEO4J_PASSWORD=visualizer-demo`) and sets
`NEO4J_WAIT=true`/`NEO4J_WAIT_SECS=90` so the container waits for a fresh Neo4j. `APP_PORT`,
`NEO4J_HTTP_PORT`, and `NEO4J_BOLT_PORT` move the published ports.

Saved colours: `x-app-env` sets `NEO4J_THEME_PATH=/data/theme.json` (the image sets the
same default) and the app service mounts the named volume `app-theme` at `/data`. Swap in a
bind mount - `./theme:/data` - to edit `theme.json` by hand or version it in a repo. Plain
`docker compose down` keeps the palette; `docker compose down -v` deletes the volume with
it. The `seed` and `smoke` services do not touch `/data`.

Checks:

```powershell
docker inspect --format '{{json .State.Health}}' neo4j-visualizer
Invoke-WebRequest http://127.0.0.1:8501/_stcore/health
```

---

## 4. Kubernetes

```
k8s/base/       namespace, serviceaccount, deployment, service, config.env, secret.env.example
k8s/overlays/local/         kind / minikube / k3d, host.docker.internal, CDN asset
k8s/overlays/production/    2 replicas, registry image, ingress, NetworkPolicy, /neo4j base
                            path, and a PersistentVolumeClaim for the saved palette
```

> **`config.env` and `secret.env` are `KEY=value` files**, consumed by kustomize's `envs:`
> loader. YAML-style `KEY: value` lines parse to an empty ConfigMap and the app silently
> starts on its defaults. Check the rendered `data:` block before applying.

### Local cluster

```powershell
python scripts/fetch_vis_assets.py
docker build -f docker/Dockerfile -t neo4j-visualizer:0.1.0 .
kind create cluster
kind load docker-image neo4j-visualizer:0.1.0 --name kind        # make k8s-build

Copy-Item k8s/overlays/local/secret.env.example k8s/overlays/local/secret.env
notepad k8s/overlays/local/secret.env
kubectl kustomize k8s/overlays/local                             # render offline first
kubectl apply -k k8s/overlays/local                              # make k8s-apply-local
kubectl -n neo4j-visualizer rollout status deployment/neo4j-visualizer
kubectl port-forward -n neo4j-visualizer svc/neo4j-visualizer 8501:8501   # make k8s-port-forward
```

On `kind` on Linux, `bolt://host.docker.internal:7687` does not resolve; use the bridge
gateway (`docker network inspect bridge` → e.g. `bolt://172.17.0.1:7687`) in
`k8s/overlays/local/config.env`.

Verify the base-path-free health route from inside the cluster:

```powershell
kubectl -n neo4j-visualizer run curl --rm -it --restart=Never --image=curlimages/curl -- `
  -sS http://neo4j-visualizer:8501/_stcore/health
```

### Production

```powershell
# 1. image
docker build -f docker/Dockerfile -t ghcr.io/example/neo4j-visualizer:0.1.0 .
docker push ghcr.io/example/neo4j-visualizer:0.1.0

# 2. Secret, out of band (the committed example values are not credentials)
kubectl create namespace neo4j-visualizer
kubectl -n neo4j-visualizer create secret generic neo4j-visualizer-secrets `
  --from-env-file=/secrets/neo4j-viz.env --dry-run=client -o yaml | kubectl apply -f -
kubectl -n neo4j-visualizer create secret tls neo4j-visualizer-tls `
  --cert=neo4j-viz.crt --key=neo4j-viz.key

# 3. manifest
kubectl kustomize k8s/overlays/production
kubectl apply -k k8s/overlays/production                          # make k8s-apply-prod
kubectl -n neo4j-visualizer rollout status deployment/neo4j-visualizer
```

What the production overlay changes:

| Area | Value |
| --- | --- |
| Image | `ghcr.io/example/neo4j-visualizer:0.1.0`, `imagePullPolicy: Always` |
| Replicas | 2, `topologySpreadConstraints` on `kubernetes.io/hostname`, `ScheduleAnyway` |
| Resources | requests `250m`/`1Gi`, limits `2`/`2Gi` |
| Probes | startup/readiness/liveness on **`/neo4j/_stcore/health`** |
| Base path | `STREAMLIT_SERVER_BASE_URL_PATH=/neo4j` |
| Connection | `NEO4J_ALLOW_BROWSER_CONFIG=false` (Secret-only credentials), `NEO4J_ENCRYPT=off` for the plain-`bolt` example; use `bolt+ssc://`/`neo4j+s://` for TLS |
| Caps | 250 nodes, 700 edges, depth 2, 1000 rows, canvas 1200, query 20 s, connect 10 s |
| Asset | `NEO4J_VIS_JS_PATH=/app/assets/vis-network/vis-network.min.js` (vendored, no CDN) |
| Storage | the `theme` volume becomes PVC `neo4j-visualizer-theme` at `/data`; `NEO4J_THEME_PATH=/data/theme.json` |
| NetworkPolicy | default-deny; ingress 8501 from `ingress-nginx`; egress 53 UDP/TCP, 7687 |
| Ingress | nginx, `path: /neo4j`, TLS `neo4j-visualizer-tls`, cookie affinity `neo4jviz-affinity`, `proxy-http-version 1.1`, 3600 s timeouts |

Rollback and teardown:

```powershell
kubectl -n neo4j-visualizer rollout undo deployment/neo4j-visualizer
kubectl -n neo4j-visualizer rollout history deployment/neo4j-visualizer
kubectl delete -k k8s/overlays/production --ignore-not-found      # make k8s-delete
```

### Storage: the saved palette

The app writes exactly one file: the colour palette the sidebar **Colours** panel saves,
at `NEO4J_THEME_PATH`.

| Shape | Where it lives | Lifetime |
| --- | --- | --- |
| Manual run | `theme.json` in the working directory | until you delete it (git-ignored) |
| Compose | named volume `app-theme`, mounted at `/data` | until `docker compose down -v` |
| Kubernetes base / local | `emptyDir` at `/data` | the life of the pod |
| Kubernetes production | claim `neo4j-visualizer-theme` at `/data` | until the claim is deleted |

- The production claim asks for `ReadWriteMany` so both replicas share one palette. On a
  storage class that only offers `ReadWriteOnce`, set `accessModes: [ReadWriteOnce]` in
  `k8s/overlays/production/pvc.yaml` and `replicas: 1` in `patch-deployment.yaml` - a
  visualiser is a per-session tool, so a single pod is the normal shape.
- `fsGroup: 10001` makes a mounted directory writable by the app user, and the image owns
  `/data`, so a plain `docker run` with no volume writes into the container layer and
  forgets the palette when the container exits - which is fine for a throwaway container.
- An unwritable path is not fatal: the panel names the reason and the app keeps serving on
  the colours it resolved at start. `NEO4J_THEME_PATH` pointing at a directory *is* a
  configuration error and is reported at startup (`... is a directory; give a file path`).
- The file is plain JSON, colours only - no host, no user, no password - and every writer
  is atomic (temp file + rename), so a crash mid-save leaves the previous palette intact.
  Copy it between environments to ship a house style, or seed one with `NEO4J_THEME`.

### Security posture (all layers)

- `runAsNonRoot`, uid/gid `10001`, `readOnlyRootFilesystem: true`, all capabilities dropped,
  `seccompProfile: RuntimeDefault`; the namespace is labelled `pod-security.kubernetes.io: restricted`.
- The three paths the app writes (`/tmp`, `/home/appuser/.streamlit`, and `/data` for the
  saved palette) are volumes; nothing else is writable.
- `automountServiceAccountToken: false` — the app needs no Kubernetes API access.
- `sessionAffinity: ClientIP` (10800 s) on the Service plus ingress cookie affinity, because
  Streamlit session state lives in one process. Scale out and a client reconnects to another
  pod: that client starts a fresh session; the app keeps no server-side state to corrupt.
- The ConfigMap name carries a content hash, so editing `config.env` and applying rolls the
  pods automatically.

---

## 5. Ingress and the base path

The production overlay serves the app at `https://neo4j-viz.example.com/neo4j` and there is
**no `rewrite-target`**: the pod is told about the prefix with
`STREAMLIT_SERVER_BASE_URL_PATH=/neo4j`, so its asset URLs, websocket route, and health
endpoint all live under `/neo4j/…`. Consequences to check when something is 404:

| Symptom | Cause |
| --- | --- |
| Page loads, assets 404 | ingress path and `STREAMLIT_SERVER_BASE_URL_PATH` disagree |
| `Websocket connection … failed`, reconnect loop | proxy missing `proxy-http-version: "1.1"` + long timeouts |
| Probes fail, pod restarts at ~90 s | probe path still `/_stcore/health` while the app serves `/neo4j/_stcore/health` |
| Session lost mid-click | affinity missing: Service `sessionAffinity` and the ingress cookie are both needed |

---

## 6. Health: web server vs Neo4j

`/_stcore/health` returns `ok` when the **web server** answers. It stays `ok` when Neo4j is
down — that is intentional, the banner is the user-facing signal and a liveness failure
would restart a pod that is doing nothing wrong.

Database reachability is checked by:

```powershell
python scripts/smoke_connect.py --schema          # exit 0 connected, 1 runtime failure, 2 bad config
docker compose --profile tools run --rm smoke
kubectl -n neo4j-visualizer exec deploy/neo4j-visualizer -- python scripts/smoke_connect.py --schema
```

The app runs the same probe at startup and after **Test** in the sidebar, and classifies the
failure into a category with a hint (see [RUNBOOK.md](RUNBOOK.md)).

---

## 7. CI

```yaml
- uses: actions/setup-python@v5
  with: { python-version: "3.11" }
- run: python -m pip install -r requirements.txt -r requirements-dev.txt
- run: python -m ruff check . && python -m ruff format --check .
- run: python -m pytest -q
- run: python -m compileall -q app scripts
- run: docker build -f docker/Dockerfile -t neo4j-visualizer:ci .
- run: kubectl kustomize k8s/base && kubectl kustomize k8s/overlays/local && kubectl kustomize k8s/overlays/production
```

The suite needs no Neo4j, no network, and no browser. In a sandbox that blocks pytest's
default temp area, use `python -m pytest -q --basetemp="$env:TEMP\nv-tmp" -p
no:cacheprovider`; the flags keep `.pytest-tmp/`, `.nv-env-tmp/`, and
`pytest-cache-files-*/` out of the working tree (all three are also git-ignored).

### What the security scan reads

`.github/workflows/security-scan.yml` renders the overlays and scans what comes back:

```bash
kubectl kustomize k8s/overlays/local      > scan-rendered/local.yaml   # needs no cluster
kubectl kustomize k8s/overlays/production > scan-rendered/production.yaml
```

A kustomize patch is not a manifest. It carries only the fields an overlay changes, and the
scanner sees a file, not the merge: pointed at `k8s/overlays/*/patch-deployment.yaml` it
reports the base's `securityContext`, capabilities, and namespace as missing, which is
findings nobody can act on. Pointed at the render it reports on the object `kubectl apply -k`
sends, which is the thing that has the security posture — so a finding there means a real pod
is wrong, and an empty report means the deployed pods are clean. The same two commands are
the manual check, and `scan-rendered/` is git-ignored. When a merge touches this workflow,
keep the render step and the dependency scan's `skip-dirs: k8s`: they are what keep the
fragment findings from coming back.
