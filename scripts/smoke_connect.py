#!/usr/bin/env python3
"""Command-line connectivity check: the same settings chain the app uses, no Streamlit.

Run this first when a deployment misbehaves.  It resolves configuration exactly like
``app.main`` does (environment, then ``.env``, then defaults), opens a real Bolt session,
and prints what the server says about itself.  ``--schema`` adds a digest of labels,
relationship types, indexes, and constraints, which is the fastest way to see whether a
permissions problem, a version difference, or a wrong database name is the actual fault.

Exit codes are scripted, so CI and the Docker/Compose smoke service can gate on them::

    0  connected (and, with --schema, the digest read cleanly)
    1  connected settings are fine but the server could not be used (auth, TLS, network)
    2  the configuration itself is invalid (fix the env vars before trying again)

Examples::

    python scripts/smoke_connect.py
    python scripts/smoke_connect.py --schema
    NEO4J_URI=neo4j+s://db.example.com:7687 python scripts/smoke_connect.py --json
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings, SettingsError
from app.db import driver as driver_module
from app.db import schema as schema_module

EXIT_OK = 0
EXIT_CONNECT = 1
EXIT_CONFIG = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoke_connect",
        description="Check connectivity to a Neo4j instance using the app's settings chain.",
    )
    parser.add_argument("--uri", help="Bolt URI, overriding NEO4J_URI for this run.")
    parser.add_argument("--user", help="User, overriding NEO4J_USER.")
    parser.add_argument("--password", help="Password, overriding NEO4J_PASSWORD.")
    parser.add_argument("--database", help="Database, overriding NEO4J_DATABASE.")
    parser.add_argument(
        "--encrypt",
        choices=["auto", "on", "off", "ssc"],
        help="Encryption mode (a mode, not a switch; ignored by bolt+s / neo4j+s URIs).",
    )
    parser.add_argument("--read-only", action="store_true", help="Require read-only mode.")
    parser.add_argument(
        "--allow-writes",
        action="store_true",
        help="Turn the read-only gate off for this run (smoke checks are read-only anyway).",
    )
    parser.add_argument(
        "--schema",
        action="store_true",
        help="Also read the schema digest: labels, types, indexes, constraints, databases.",
    )
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable summary.")
    parser.add_argument("--quiet", action="store_true", help="Print only the final verdict line.")
    return parser


def resolve_settings(args: argparse.Namespace) -> Settings:
    """Settings from the chain, with any CLI flag layered on top."""
    if args.uri:
        os.environ["NEO4J_URI"] = args.uri
    if args.user:
        os.environ["NEO4J_USER"] = args.user
    if args.password:
        os.environ["NEO4J_PASSWORD"] = args.password
    if args.database:
        os.environ["NEO4J_DATABASE"] = args.database
    if args.encrypt:
        os.environ["NEO4J_ENCRYPT"] = args.encrypt
    settings = Settings.resolve()
    if args.read_only:
        settings = dataclasses.replace(settings, readonly=True)
    if args.allow_writes:
        settings = dataclasses.replace(settings, readonly=False)
    settings.validate()
    return settings


def print_schema(snapshot: schema_module.SchemaSnapshot, *, verbose: bool) -> None:
    """A compact schema digest - the parts that identify the database at a glance."""
    print(f"labels          {len(snapshot.labels)}")
    for item in snapshot.labels[:25]:
        print(f"  :{item.label:<24} {item.count}")
    if len(snapshot.labels) > 25:
        print(f"  ... {len(snapshot.labels) - 25} more")
    print(f"rel types       {len(snapshot.relationship_types)}")
    for item in snapshot.relationship_types[:25]:
        print(f"  :{item.type:<24} {item.count}")
    print(f"properties      {len(snapshot.properties)}")
    print(f"indexes         {len(snapshot.indexes)}")
    print(f"constraints     {len(snapshot.constraints)}")
    print(f"databases       {', '.join(db.name for db in snapshot.databases) or '(unreported)'}")
    print(f"totals          {snapshot.counts_note}")
    if snapshot.failures:
        print("sections the server did not answer:")
        for name, reason in snapshot.failures.items():
            # The server's own text, redacted and capped: a failed `SHOW` can quote the
            # connection string, and a wall of detail is not a smoke report.
            print(f"  {name}: {driver_module.safe_error_text(reason)}")
    if verbose:
        for item in snapshot.properties[:40]:
            types = ", ".join(item.types)
            print(f"  property {item.name:<24} {item.count:>8}  {types}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = resolve_settings(args)
    except SettingsError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        print(
            "Fix the environment (see .env.example); the app applies the same rules.",
            file=sys.stderr,
        )
        return EXIT_CONFIG

    probe = driver_module.probe(settings)
    if args.json:
        # `probe.summary` is Settings.safe_summary() plus timings: its password row is a
        # literal, so this payload is safe to paste into a ticket or pipe into jq.
        payload: dict[str, object] = {"ok": probe.ok, "summary": probe.summary}
        if probe.ok and args.schema:
            with closing(driver_module.open_driver(settings)) as driver:
                payload["schema"] = schema_module.read_schema(driver, settings).as_dict()
        print(json.dumps(payload, indent=2, default=str))
        return EXIT_OK if probe.ok else EXIT_CONNECT

    if not args.quiet:
        print(f"target   {settings.server_description}")
        for name, value in settings.safe_summary().items():
            print(f"         {name:<28} {value}")
        print(f"asset    {settings.vis_asset_label}")
    if probe.ok:
        print(f"OK       connected in {probe.elapsed_label}")
        for line in probe.detail_lines:
            print(f"         {line}")
    else:
        print(f"FAILED   {probe.category}: {probe.message}", file=sys.stderr)
        for hint in probe.hints:
            print(f"         - {hint}", file=sys.stderr)

    if probe.ok and args.schema:
        try:
            with closing(driver_module.open_driver(settings)) as driver:
                snapshot = schema_module.read_schema(driver, settings)
        except Exception as exc:  # noqa: BLE001 - a schema read must not crash a smoke run
            print(f"schema read failed: {driver_module.safe_error_text(exc)}", file=sys.stderr)
            return EXIT_CONNECT
        if not args.quiet:
            print_schema(snapshot, verbose=True)
        if snapshot.is_empty:
            print(
                "schema is empty - the user may lack rights on the system database", file=sys.stderr
            )
            return EXIT_CONNECT
    return EXIT_OK if probe.ok else EXIT_CONNECT


if __name__ == "__main__":
    raise SystemExit(main())
