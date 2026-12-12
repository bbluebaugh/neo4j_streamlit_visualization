"""Streamlit entry point: page setup, sidebar, and the seven tabs - in that order.

Boot order matters and is fixed:

1. ``init_state()`` seeds every ``nv_*`` key and resolves settings (env ▸ secrets ▸
   defaults), so every widget below can assume the keys exist.
2. ``st.set_page_config`` - Streamlit requires it before the first rendered element.
3. ``theme.css()`` once, for the badges and metric cards every tab reuses.
4. The sidebar owns connection state: probe, database picker, and the credential form when
   browser configuration is allowed; ``appearance`` adds the colour panel under it, and both
   write through ``app.state`` so the active theme is the one every drawing reads.
5. Tabs in the order **Graph · Table · Charts · Cypher · Schema · Insights · Dashboards**,
   each a module whose ``render(st, store)`` only reads the caches - except Dashboards,
   which reads (and, when writes are switched on, writes) saved views in the database.

Nothing here touches Neo4j directly; the tabs call ``app.db`` through their modules, and
``app.state`` is the only writer of session state.  Run it with ``streamlit run app/main.py``
(or ``make run``); the same file is the container's entrypoint target.
"""

from __future__ import annotations

import logging

import streamlit as st

from app import __version__
from app.core import theme
from app.db import driver as driver_module
from app.state import TABS, init_state
from app.ui import (
    appearance,
    charts_tab,
    connection,
    cypher_tab,
    dashboards_tab,
    graph_tab,
    insights_tab,
    schema_tab,
    table_tab,
)

__all__ = ["main"]

_TAB_MODULES = {
    "Graph": graph_tab,
    "Table": table_tab,
    "Charts": charts_tab,
    "Cypher": cypher_tab,
    "Schema": schema_tab,
    "Insights": insights_tab,
    "Dashboards": dashboards_tab,
}


def _configure_logging(store) -> None:
    """Set the app's log level from ``NEO4J_LOG_LEVEL``. Secrets are never logged.

    Driver errors reach the UI through ``app.db.driver``, which scrubs credentials first,
    so a DEBUG log in a container cannot leak a password.
    """
    level = getattr(logging, store.settings.log_level.upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("neo4j").setLevel(max(level, logging.INFO))


def _banner(store) -> None:
    """A one-line status strip above the tabs: what is connected, and what is capped."""
    settings = store.settings
    probe = store.probe
    if probe is not None and probe.ok:
        st.markdown(
            f'<div class="nv-kv"><span class="nv-key">Server</span>'
            f"{theme.escape(probe.server_version or 'connected')} · "
            f"{theme.escape(settings.database_label)} · read-only {settings.readonly}</div>",
            unsafe_allow_html=True,
        )
        return
    message = probe.message if probe is not None else "Connection not tested."
    st.error(f"Not connected: {message}")
    hints = list(probe.hints) if probe is not None else []
    for hint in hints:
        st.markdown(f'<div class="nv-warn">{theme.escape(hint)}</div>', unsafe_allow_html=True)


def main() -> None:
    """Render the whole app for one session (Streamlit reruns this on every interaction)."""
    store = init_state()
    settings = store.settings
    driver_module.install_shutdown_hook()

    st.set_page_config(
        page_title=settings.app_title,
        page_icon="🕸️",
        layout="wide",
        initial_sidebar_state="expanded",
        menu_items={"about": f"neo4j-visualizer {__version__} · {settings.server_description}"},
    )
    _configure_logging(store)
    st.markdown(theme.css(), unsafe_allow_html=True)

    connection.render_sidebar(st, store)
    appearance.render(st, store)
    _banner(store)

    tabs = st.tabs(list(TABS))
    for tab, name in zip(tabs, TABS, strict=True):
        with tab:
            _TAB_MODULES[name].render(st, store)

    st.caption(
        f"neo4j-visualizer {__version__} · {settings.server_description} · "
        f"caps {settings.max_graph_nodes} nodes / {settings.max_graph_edges} edges / "
        f"{settings.max_query_rows} rows · graph asset: {settings.vis_asset_label}"
    )


if __name__ == "__main__":
    main()
