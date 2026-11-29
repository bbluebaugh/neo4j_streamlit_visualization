#!/usr/bin/env python3
"""Vendor the vis-network bundle so the canvas works without the public internet.

The Graph tab embeds a hand-built HTML page in an iframe (``streamlit.components.v1.html``)
and that page needs ``vis-network``.  Two sources, in order:

1. a local file, ``NEO4J_VIS_JS_PATH`` (the default is ``assets/vis-network/vis-network.min.js``);
2. the CDN, ``NEO4J_VIS_JS_URL``, used only when the file is missing - which means the
   *browser* needs internet access, not the server.

Run this on a connected machine, then build the image.  The Dockerfile copies
``assets/`` into the image, so a vendored bundle keeps an air-gapped deployment working:

    python scripts/fetch_vis_assets.py             # download into assets/vis-network/
    python scripts/fetch_vis_assets.py --check     # offline: is the bundle already there?
    python scripts/fetch_vis_assets.py --url https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js

Exit codes::

    0  bundle present (downloaded, or --check found a usable file)
    1  failed (no network, blocked download, or the payload looks wrong)
    2  invalid arguments
"""

from __future__ import annotations

import argparse
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import DEFAULT_VIS_JS_PATH
from app.core import render as render_module

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_ARGS = 2

DEFAULT_URL = render_module.DEFAULT_VIS_JS_URL
USER_AGENT = "neo4j-visualizer/0.1 (asset vendoring)"
MIN_BYTES = 100_000
MARKERS = ("vis", "Network")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fetch_vis_assets",
        description="Download the vis-network bundle into assets/vis-network/.",
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_URL,
        help=f"Source URL (default: the pinned bundle used by the app: {DEFAULT_URL}).",
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_VIS_JS_PATH,
        help=f"Destination path (default: {DEFAULT_VIS_JS_PATH}, relative to this project).",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    parser.add_argument(
        "--force", action="store_true", help="Overwrite an existing file without asking."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Do not download. Report whether the destination already holds a usable bundle.",
    )
    return parser


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resolve_out(args: argparse.Namespace) -> Path:
    out = Path(args.out)
    if not out.is_absolute():
        out = project_root() / out
    return out


def looks_like_bundle(payload: bytes) -> tuple[bool, str]:
    """Cheap sanity check: a real UMD bundle is large and mentions its own globals."""
    if len(payload) < MIN_BYTES:
        return False, f"only {len(payload)} bytes - looks like an error page, not a bundle"
    text = payload[:2000].decode("utf-8", "replace") + payload[-2000:].decode("utf-8", "replace")
    missing = [marker for marker in MARKERS if marker.lower() not in text.lower()]
    if missing:
        return False, f"no sign of {', '.join(missing)} in the first and last kilobytes"
    return True, "ok"


def write_readme(destination: Path) -> None:
    readme = destination.parent / "README.md"
    if readme.exists():
        return
    readme.write_text(
        "# Vendored graph assets\n"
        "\n"
        "`vis-network.min.js` is the standalone UMD bundle the Graph tab embeds.\n"
        "\n"
        "It is downloaded by `python scripts/fetch_vis_assets.py` (run that on a connected\n"
        "machine), then baked into the container image by `docker/Dockerfile`, and mounted at\n"
        "`/app/assets/vis-network/vis-network.min.js` - which is what the k8s ConfigMap points\n"
        "`NEO4J_VIS_JS_PATH` at. Delete the file and the app falls back to the CDN, which\n"
        "requires the *browser* to reach the internet.\n",
        encoding="utf-8",
    )


def report(destination: Path, *, env_name: str = "NEO4J_VIS_JS_PATH") -> None:
    size = destination.stat().st_size
    print(f"bundle      {destination}")
    print(f"size        {size:,} bytes")
    print(f"environment {env_name}={destination}")


def check(destination: Path) -> int:
    if not destination.exists():
        print(f"missing     {destination}")
        print("Download it with:  python scripts/fetch_vis_assets.py")
        print(
            "Without the file the canvas loads vis-network from the CDN, so every browser\n"
            "that opens the app needs internet access."
        )
        return EXIT_FAILED
    payload = destination.read_bytes()
    ok, reason = looks_like_bundle(payload)
    if not ok:
        print(f"suspect     {destination}: {reason}", file=sys.stderr)
        print("Re-download it:  python scripts/fetch_vis_assets.py --force", file=sys.stderr)
        return EXIT_FAILED
    report(destination)
    print("status      usable offline")
    return EXIT_OK


def download(args: argparse.Namespace, destination: Path) -> int:
    if not args.url.lower().startswith("https://"):
        print(f"refusing a non-HTTPS source: {args.url}", file=sys.stderr)
        return EXIT_ARGS
    if destination.exists() and not args.force:
        ok, reason = looks_like_bundle(destination.read_bytes())
        if ok:
            report(destination)
            print("status      already present (use --force to replace)")
            return EXIT_OK
        print(f"existing file looks wrong ({reason}); replacing it", file=sys.stderr)
    print(f"fetching    {args.url}")
    request = urllib.request.Request(args.url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            payload = response.read()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        print(f"download failed: {exc}", file=sys.stderr)
        print(
            "This machine has no route to the CDN. Copy the file in by hand, or set\n"
            "NEO4J_VIS_JS_PATH to a local bundle; the app also honours NEO4J_VIS_JS_URL."
        )
        return EXIT_FAILED
    ok, reason = looks_like_bundle(payload)
    if not ok:
        print(f"refusing to save {args.url}: {reason}", file=sys.stderr)
        return EXIT_FAILED
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f"{destination.name}.part")
    temporary.write_bytes(payload)
    os.replace(temporary, destination)
    report(destination)
    print(f"status      downloaded {len(payload):,} bytes from {args.url}")
    write_readme(destination)
    print("note        assets/vis-network/README.md explains how this file is used")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    destination = resolve_out(args)
    if args.check:
        return check(destination)
    return download(args, destination)


if __name__ == "__main__":
    raise SystemExit(main())
