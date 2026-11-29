"""The Streamlit-facing layer: one module per tab plus shared pieces.

Layout rules that used to be spread across this package are recorded in each module's
docstring; the tab order and the placement of credentials are fixed by
``docs/PLAN.md``:

* sidebar: connection status, database picker, and (when enabled) the credential form
* tabs, in order: **Graph · Table · Cypher · Schema · Insights**
* the graph canvas is the only place that embeds HTML from ``app.core.render``
* credentials are never read back from a tab - they live in the sidebar alone

Modules here import Streamlit; ``app/core`` and ``app/db`` never do.
"""

from __future__ import annotations

__all__ = [
    "connection",
    "cypher_tab",
    "explorer",
    "graph_tab",
    "insights_tab",
    "schema_tab",
    "table_tab",
    "widgets",
]
