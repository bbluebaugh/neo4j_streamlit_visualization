# Vendored browser assets

The canvas is plain HTML + [vis-network](https://visjs.github.io/vis-network/docs/network/).
By default the app loads `vis-network.min.js` from a CDN, which needs browser-side internet
access. To render on an offline network, vendor the file here:

```bash
python scripts/fetch_vis_assets.py
```

That writes `vis-network.min.js` next to this README. The app picks it up automatically
because `NEO4J_VIS_JS_PATH` points at it, and the footer of the app then says
`local: .../vis-network.min.js` instead of naming the CDN.

| Key | Meaning |
| --- | --- |
| `NEO4J_VIS_JS_PATH` | Local file to serve. Empty means "use the CDN". |
| `NEO4J_VIS_JS_URL` | CDN URL to embed. Default: `https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js`. |

Notes:

- `*.js` under this directory is git-ignored (a build artifact) and is copied into the
  Docker image by `docker/Dockerfile`, which is why you should vendor **before**
  `docker build` if the target cluster has no egress.
- The Kubernetes base sets `NEO4J_VIS_JS_PATH=/app/assets/vis-network/vis-network.min.js`;
  the local overlay clears it (empty value) so browser-side CDN loading stays visible in
  development.
- A missing or empty file is not an error: the app falls back to the CDN and the footer
  reports which source is in use.
- Pinning the version in `NEO4J_VIS_JS_URL` is intentional: the canvas HTML embeds the URL
  verbatim, so a floating tag can break the viewer without a code change.
