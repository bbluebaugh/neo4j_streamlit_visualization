"""The Table tab: the last Cypher result as a grid, plus CSV/JSON export.

The result cache (:data:`app.state.KEY_RESULT`) is shared with the Cypher tab, so this tab
is a pure *view*: it never runs a query.  A row cell that holds a node renders as its
labels and title, a relationship as ``-[TYPE]-``; full properties are one click away on
the Graph tab, which keeps the grid narrow enough to read.
"""

from __future__ import annotations

import json
from typing import Any

from app.core import theme
from app.db import results as results_module
from app.ui import widgets

__all__ = ["cell_label", "render", "rows_as_dicts"]


def cell_label(value: Any) -> Any:
    """Render one Neo4j value as something a table cell can show."""
    if value is None:
        return ""
    if isinstance(value, results_module.NodeRecord):
        labels = ":".join(value.labels) if value.labels else "Node"
        title = value.properties.get("name") or value.properties.get("title") or value.id
        return f"({labels}) {theme.truncate(str(title))}"
    if isinstance(value, results_module.RelationshipRecord):
        return f"-[{value.type}]->"
    if isinstance(value, results_module.PathRecord):
        return f"path: {len(value.nodes)} nodes / {len(value.relationships)} rels"
    if isinstance(value, (list, tuple, set, frozenset)):
        parts = ", ".join(str(cell_label(item)) for item in value)
        return theme.truncate(parts)
    if isinstance(value, dict):
        parts = ", ".join(f"{key}={cell_label(item)}" for key, item in value.items())
        return theme.truncate(parts)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return value
    return theme.truncate(str(value))


def rows_as_dicts(result: Any) -> list[dict[str, Any]]:
    """The result's rows as flat, display-ready mappings (the export shape)."""
    if not result.rows:
        return []
    columns = result.columns or [f"column_{index + 1}" for index in range(len(result.rows[0]))]
    return [
        {column: cell_label(value) for column, value in zip(columns, row, strict=False)}
        for row in result.rows
    ]


def render(st: Any, store: Any) -> None:
    """Render the Table tab from the cached query result."""
    result = store.result
    if result is None:
        widgets.empty_state(
            st,
            "No query result yet",
            "Run a statement in the Cypher tab; its rows land here, ready to export.",
        )
        return

    widgets.metric_row(
        st,
        [
            ("Rows", len(result.rows)),
            ("Columns", result.column_count),
            ("Elapsed", result.elapsed_label),
            ("Truncated", "yes" if result.truncated else "no"),
        ],
    )
    if result.truncated_note:
        st.markdown(
            f'<div class="nv-warn">{theme.escape(result.truncated_note)}</div>',
            unsafe_allow_html=True,
        )
    if result.summary:
        st.caption(result.summary)
    if result.counters:
        st.caption(results_module.summarize_counters(result.counters))

    rows = rows_as_dicts(result)
    if rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
    else:
        widgets.empty_state(
            st, "The query returned no rows", "Check the filters and the parameter values."
        )

    columns = st.columns(2)
    widgets.download_button(
        columns[0],
        "Export CSV",
        widgets.csv_text(rows),
        "query-result.csv",
        "text/csv",
    )
    widgets.download_button(
        columns[1],
        "Export JSON",
        json.dumps(rows, indent=2, default=str),
        "query-result.json",
        "application/json",
    )

    if result.notifications:
        with st.expander(f"Server notifications ({len(result.notifications)})"):
            for note in result.notifications:
                st.markdown(
                    f'<div class="nv-warn">{theme.escape(note)}</div>', unsafe_allow_html=True
                )
