"""The Schema tab: what the database actually contains.

Every section is optional.  ``app.db.schema`` probes with several Cypher spellings (5.x
``SHOW ...`` and 4.x ``CALL db...``) and records a failure reason per section, so an old
Neo4j shows the parts it can and names the parts it cannot - an empty tab never means
"nothing exists" without saying why.

The snapshot is cached in session state (``KEY_SCHEMA``) and refreshed from the sidebar;
this tab only reads the cache.
"""

from __future__ import annotations

import json
from typing import Any

from app.core import theme
from app.ui import widgets

__all__ = ["render"]


def _section(st: Any, title: str, items: list[Any], rows: list[dict[str, Any]]) -> None:
    """One schema section: a heading with a count and a grid, or a note when empty."""
    widgets.section(st, f"{title} ({len(items)})")
    if not rows:
        st.caption("Nothing reported by the server for this section.")
        return
    st.dataframe(rows, use_container_width=True, hide_index=True)


def render(st: Any, store: Any) -> None:
    """Render the Schema tab from the cached snapshot."""
    snapshot = store.schema
    if snapshot is None:
        widgets.empty_state(
            st,
            "Schema not read yet",
            "Press **Refresh schema** in the sidebar to read labels, types, indexes, and constraints.",
        )
        return

    widgets.metric_row(
        st,
        [
            ("Labels", len(snapshot.labels)),
            ("Relationship types", len(snapshot.relationship_types)),
            ("Properties", len(snapshot.properties)),
            ("Indexes", len(snapshot.indexes)),
            ("Constraints", len(snapshot.constraints)),
            ("Nodes", snapshot.node_count if snapshot.node_count is not None else "?"),
        ],
    )
    st.caption(snapshot.counts_note)

    if snapshot.failures:
        widgets.section(st, "Sections the server did not answer")
        for name, reason in snapshot.failures.items():
            st.markdown(
                f'<div class="nv-warn"><span class="nv-key">{theme.escape(name)}</span> '
                f"{theme.escape(reason)}</div>",
                unsafe_allow_html=True,
            )

    badges = "".join(
        theme.badge(item.label, item.count, title=f"{item.count} nodes labelled :{item.label}")
        for item in snapshot.labels
    )
    if badges:
        widgets.section(st, "Labels")
        st.markdown(f'<div class="nv-badges">{badges}</div>', unsafe_allow_html=True)

    type_badges = "".join(
        theme.badge(
            item.type,
            item.count,
            title=f"{item.count} relationships of type :{item.type}",
        )
        for item in snapshot.relationship_types
    )
    if type_badges:
        widgets.section(st, "Relationship types")
        st.markdown(f'<div class="nv-badges">{type_badges}</div>', unsafe_allow_html=True)

    _section(
        st,
        "Properties",
        snapshot.properties,
        [
            {
                "name": item.name,
                "count": item.count,
                "types": ", ".join(item.types),
            }
            for item in snapshot.properties
        ],
    )
    _section(
        st,
        "Indexes",
        snapshot.indexes,
        [
            {
                "name": item.name,
                "labels": ":".join(item.labels),
                "properties": ", ".join(item.properties),
                "type": item.type,
                "unique": "yes" if item.unique else "no",
                "state": item.state,
            }
            for item in snapshot.indexes
        ],
    )
    _section(
        st,
        "Constraints",
        snapshot.constraints,
        [
            {
                "name": item.name,
                "type": item.type,
                "labels": ":".join(item.labels),
                "properties": ", ".join(item.properties),
                "schema": item.schema,
            }
            for item in snapshot.constraints
        ],
    )
    _section(
        st,
        "Databases",
        snapshot.databases,
        [
            {
                "name": item.name,
                "home": "yes" if item.home else "no",
                "current": "yes" if item.current else "no",
                "default": "yes" if item.default else "no",
                "addresses": ", ".join(item.addresses),
            }
            for item in snapshot.databases
        ],
    )

    widgets.download_button(
        st,
        "Export schema as JSON",
        json.dumps(snapshot.as_dict(), indent=2, default=str),
        "schema.json",
        "application/json",
    )
