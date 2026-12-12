#!/usr/bin/env python3
"""Seed a small, clearly-marked demo graph so the visualizer has something to draw.

Everything this script writes carries the label ``Neo4jVizDemo`` and the property
``demo: true``, and every statement is ``MERGE``-based, so re-running it is a no-op.  That
is also what makes cleanup exact: ``--clean`` detaches and deletes only that label, never
your own data.

The script refuses to write without ``--yes``.  Without the flag it prints the statements
it would run, which is the safest way to review what lands in the database:

    python scripts/seed_demo_graph.py            # dry run, prints the plan, writes nothing
    python scripts/seed_demo_graph.py --yes      # writes
    python scripts/seed_demo_graph.py --clean --yes

Exit codes::

    0  wrote (or cleaned) successfully, or a dry run finished
    1  the server refused the work (connectivity, auth, permissions)
    2  invalid configuration
    3  refused: writes need the explicit --yes flag
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings, SettingsError
from app.db import driver as driver_module
from app.db import results as results_module

DEMO_LABEL = "Neo4jVizDemo"

EXIT_OK = 0
EXIT_CONNECT = 1
EXIT_CONFIG = 2
EXIT_REFUSED = 3

PEOPLE = [
    {"name": "Ada Lovelace", "title": "Analyst", "city": "London", "born": 1815},
    {"name": "Charles Babbage", "title": "Engineer", "city": "London", "born": 1791},
    {"name": "Grace Hopper", "title": "Rear Admiral", "city": "New York", "born": 1906},
    {"name": "Alan Turing", "title": "Mathematician", "city": "Manchester", "born": 1912},
    {"name": "Katherine Johnson", "title": "Mathematician", "city": "Hampton", "born": 1918},
    {"name": "Edsger Dijkstra", "title": "Scientist", "city": "Austin", "born": 1930},
    {"name": "Barbara Liskov", "title": "Professor", "city": "Cambridge", "born": 1939},
    {"name": "Donald Knuth", "title": "Professor", "city": "Stanford", "born": 1938},
    {"name": "Margaret Hamilton", "title": "Engineer", "city": "Cambridge", "born": 1936},
    {"name": "Jean Bartik", "title": "Programmer", "city": "Philadelphia", "born": 1924},
    {"name": "Radia Perlman", "title": "Engineer", "city": "Cambridge", "born": 1951},
    {"name": "Frances Allen", "title": "Compiler Engineer", "city": "San Jose", "born": 1932},
]

COMPANIES = [
    {"name": "Analytical Engines Ltd", "founded": 1834, "city": "London"},
    {"name": "Harvard Computation Lab", "founded": 1944, "city": "Cambridge"},
    {"name": "Bell Labs", "founded": 1925, "city": "New York"},
    {"name": "NASA Langley", "founded": 1917, "city": "Hampton"},
]

CITIES = [
    {"name": "London", "country": "UK", "population": 9000000},
    {"name": "Cambridge", "country": "US", "population": 118000},
    {"name": "New York", "country": "US", "population": 8300000},
]

KNOWS = [
    ("Ada Lovelace", "Charles Babbage", 1843),
    ("Alan Turing", "Charles Babbage", 1936),
    ("Grace Hopper", "Howard Aiken", 1944),
    ("Alan Turing", "Katherine Johnson", 1945),
    ("Edsger Dijkstra", "Barbara Liskov", 1967),
    ("Barbara Liskov", "Donald Knuth", 1972),
    ("Radia Perlman", "Edsger Dijkstra", 1976),
    ("Margaret Hamilton", "Grace Hopper", 1963),
    ("Jean Bartik", "Margaret Hamilton", 1950),
    ("Frances Allen", "Jean Bartik", 1957),
]

WORKS_IN = [
    ("Ada Lovelace", "Analytical Engines Ltd", 1843),
    ("Grace Hopper", "Harvard Computation Lab", 1944),
    ("Katherine Johnson", "NASA Langley", 1953),
    ("Margaret Hamilton", "NASA Langley", 1963),
    ("Radia Perlman", "Bell Labs", 1976),
]

STATEMENTS: list[tuple[str, list[dict[str, object]]]] = [
    (
        f"""
UNWIND $rows AS row
MERGE (p:Person:{DEMO_LABEL} {{name: row.name}})
SET p.title = row.title, p.city = row.city, p.born = row.born, p.demo = true
""".strip(),
        PEOPLE,
    ),
    (
        f"""
UNWIND $rows AS row
MERGE (c:Company:{DEMO_LABEL} {{name: row.name}})
SET c.founded = row.founded, c.city = row.city, c.demo = true
""".strip(),
        COMPANIES,
    ),
    (
        f"""
UNWIND $rows AS row
MERGE (c:City:{DEMO_LABEL} {{name: row.name}})
SET c.country = row.country, c.population = row.population, c.demo = true
""".strip(),
        CITIES,
    ),
    (
        f"""
UNWIND $rows AS row
MATCH (a:Person:{DEMO_LABEL} {{name: row.from}}), (b:Person:{DEMO_LABEL} {{name: row.to}})
MERGE (a)-[k:KNOWS]->(b)
SET k.since = row.since, k.demo = true
""".strip(),
        [{"from": a, "to": b, "since": year} for a, b, year in KNOWS],
    ),
    (
        f"""
UNWIND $rows AS row
MATCH (p:Person:{DEMO_LABEL} {{name: row.who}}), (c:Company:{DEMO_LABEL} {{name: row.company}})
MERGE (p)-[w:WORKS_IN]->(c)
SET w.since = row.since, w.demo = true
""".strip(),
        [{"who": who, "company": company, "since": since} for who, company, since in WORKS_IN],
    ),
    (
        f"""
UNWIND $rows AS row
MATCH (p:Person:{DEMO_LABEL} {{name: row.who}}), (c:City:{DEMO_LABEL} {{name: p.city}})
MERGE (p)-[l:LOCATED_IN]->(c)
SET l.demo = true
""".strip(),
        [{"who": person["name"]} for person in PEOPLE],
    ),
    (
        f"""
UNWIND $rows AS row
MATCH (c:Company:{DEMO_LABEL} {{name: row.company}}), (city:City:{DEMO_LABEL} {{name: row.city}})
MERGE (c)-[h:HEADQUARTERED_IN]->(city)
SET h.demo = true
""".strip(),
        [{"company": company["name"], "city": company["city"]} for company in COMPANIES],
    ),
]

CLEAN_STATEMENT = f"MATCH (n:{DEMO_LABEL}) DETACH DELETE n"
COUNT_STATEMENT = f"MATCH (n:{DEMO_LABEL}) RETURN count(n) AS total"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seed_demo_graph",
        description=f"Seed a demo graph whose nodes are all labelled {DEMO_LABEL}.",
    )
    parser.add_argument("--uri", help="Bolt URI, overriding NEO4J_URI.")
    parser.add_argument("--user", help="User, overriding NEO4J_USER.")
    parser.add_argument("--password", help="Password, overriding NEO4J_PASSWORD.")
    parser.add_argument("--database", help="Database, overriding NEO4J_DATABASE.")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Actually write. Without it this is a dry run that prints the plan.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help=f"Delete every {DEMO_LABEL} node (with --yes) instead of seeding.",
    )
    return parser


def resolve_settings(args: argparse.Namespace) -> Settings:
    """Settings with CLI overrides, with the read-only gate lifted for the write."""
    if args.uri:
        os.environ["NEO4J_URI"] = args.uri
    if args.user:
        os.environ["NEO4J_USER"] = args.user
    if args.password:
        os.environ["NEO4J_PASSWORD"] = args.password
    if args.database:
        os.environ["NEO4J_DATABASE"] = args.database
    settings = Settings.resolve()
    settings.validate()
    # The write is deliberate and gated by --yes, so lift the app's read-only guard.
    return dataclasses.replace(settings, readonly=False)


def preview() -> None:
    print(f"This would write a demo graph under the label :{DEMO_LABEL}")
    print(
        f"  {len(PEOPLE)} People, {len(COMPANIES)} Companies, {len(CITIES)} Cities, "
        f"{len(KNOWS)} KNOWS, {len(WORKS_IN)} WORKS_IN, "
        f"{len(PEOPLE)} LOCATED_IN, {len(COMPANIES)} HEADQUARTERED_IN"
    )
    print("Statements:")
    for statement, rows in STATEMENTS:
        first_line = statement.splitlines()[0]
        print(f"  {first_line} ... $rows={len(rows)} row(s)")
    print()
    print("Re-running is a no-op (MERGE-based). To remove everything:")
    print("  python scripts/seed_demo_graph.py --clean --yes")
    print()
    print("Refusing to write without --yes. Add it to proceed.")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = resolve_settings(args)
    except SettingsError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    if not args.yes:
        preview()
        return EXIT_REFUSED

    print(f"target {settings.server_description} (read-only gate lifted by --yes)")
    try:
        with closing(driver_module.open_driver(settings)) as driver:
            with driver.session(**settings.session_kwargs()) as session:
                if args.clean:
                    total = session.run(COUNT_STATEMENT).single()["total"]
                    session.run(CLEAN_STATEMENT).consume()
                    print(f"deleted {total} {DEMO_LABEL} node(s) and their relationships")
                    return EXIT_OK
                for statement, rows in STATEMENTS:
                    summary = session.run(statement, rows=rows).consume()
                    counters = results_module.counters_from_summary(summary)
                    print(
                        f"  {results_module.summarize_counters(counters)}  <- {statement.splitlines()[0]}"
                    )
                remaining = session.run(COUNT_STATEMENT).single()["total"]
                print(f"demo graph now has {remaining} {DEMO_LABEL} nodes")
    except Exception as exc:  # noqa: BLE001 - report the server's own message
        # Redacted and capped: a driver failure quotes the connection string it used.
        print(f"seed failed: {driver_module.safe_error_text(exc)}", file=sys.stderr)
        print(
            "The account needs write access on the target database, and the app's read-only "
            "gate must be lifted (NEO4J_READONLY=false) for the visualizer to show this data "
            "in a browser-configured session.",
            file=sys.stderr,
        )
        return EXIT_CONNECT
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
