"""Sidebar: connection status, database picker, and the optional credential form.

Credentials are read here and nowhere else.  The form only appears when
``NEO4J_ALLOW_BROWSER_CONFIG`` is true (the default): a production deployment sets it to
false, so the browser never gets a box to type a password into and the app runs entirely
off environment variables and secrets.

Applied changes are stored as *overrides* on top of ``Settings.resolve()`` (see
:mod:`app.state`), which keeps one rule: the environment is the source of truth, and a
runtime edit is a session-scoped patch that a redeploy replaces.
"""

from __future__ import annotations

from typing import Any

from app import __version__
from app.config import ENCRYPTION_MODES, Settings
from app.core import theme
from app.db import driver as driver_module
from app.db import schema as schema_module

__all__ = ["render_sidebar", "status_badge"]

_ENCRYPT_LABELS = {
    "auto": "auto (from the URI scheme)",
    "on": "on (verify the certificate)",
    "ssc": "ssc (self-signed certificate)",
    "off": "off (plaintext Bolt)",
}


def status_badge(probe: Any) -> str:
    """One pill summarising the last connection probe: green, red, or grey.

    Takes a :class:`app.db.driver.ConnectionProbe` (or ``None`` before the first probe)
    and returns HTML; the caller embeds it with ``unsafe_allow_html``.
    """
    if probe is None:
        return (
            '<span class="nv-badge" style="background:#7f9bb3">'
            f'<span class="nv-dot" style="background:{theme._text_color_for("#7f9bb3")}"></span>'
            "Not tested</span>"
        )
    ok = bool(getattr(probe, "ok", False))
    colour = "#5ec48a" if ok else "#e06c75"
    text = str(getattr(probe, "badge", "") or ("Connected" if ok else "Not connected"))
    title = str(getattr(probe, "message", "") or "")
    title_attr = f' title="{theme.escape(title, quote=True)}"' if title else ""
    return (
        f'<span class="nv-badge" style="background:{colour}"{title_attr}>'
        f'<span class="nv-dot" style="background:{theme._text_color_for(colour)}"></span>'
        f"{theme.escape(text)}</span>"
    )


def _probe(store: Any, st: Any) -> Any:
    """Probe the active connection; the result is cached in session state."""
    settings = store.settings
    with st.spinner(f"Connecting to {settings.server_description} ..."):
        probe = driver_module.probe(settings)
    store.set_probe(probe)
    if probe.ok:
        store.clear_errors()
    return probe


def _read_schema(store: Any, st: Any) -> Any:
    """Read a schema snapshot with the shared driver pool."""
    settings = store.settings
    registry = driver_module.default_registry()
    with st.spinner("Reading schema ..."):
        try:
            snapshot = schema_module.read_schema(registry.get(settings), settings)
        except Exception as exc:  # noqa: BLE001 - surfaced in the UI, never re-raised
            store.add_error(f"Schema read failed: {driver_module.scrub_secrets(str(exc))}")
            return None
    store.set_schema(snapshot)
    return snapshot


def _database_picker(st: Any, store: Any, settings: Settings) -> None:
    """Pick the active database: a picker when the schema lists them, else free text."""
    snapshot = store.schema
    names = (
        [database.name for database in snapshot.databases]
        if snapshot is not None and snapshot.databases
        else []
    )
    if names:
        current = settings.database or names[0]
        labels = [f"{name} (home)" if _is_home(snapshot, name) else name for name in names]
        index = names.index(current) if current in names else 0
        choice = st.selectbox(
            "Database",
            options=list(range(len(names))),
            index=index,
            format_func=lambda position: labels[position],
            key="nv_input_database",
            help="Queries and the graph explorer run against this database.",
        )
        if names[choice] != current:
            store.apply_changes(database=names[choice])
            st.rerun()
        return
    typed = st.text_input(
        "Database",
        value=settings.database or "",
        key="nv_input_database_text",
        placeholder="<home database>",
        help="Leave empty for the default (home) database.",
    )
    if (typed.strip() or None) != (settings.database or None):
        store.apply_changes(database=typed.strip() or None)
        st.rerun()


def _is_home(snapshot: Any, name: str) -> bool:
    for database in snapshot.databases:
        if database.name == name:
            return bool(database.home)
    return False


def _credential_form(st: Any, store: Any, settings: Settings) -> None:
    """The runtime connection form. Only rendered when browser config is allowed."""
    with st.expander("Connection settings", expanded=False):
        st.caption(
            "Changes apply to this browser session on top of the environment "
            "(``NEO4J_URI`` and friends). A redeploy replaces them."
        )
        with st.form("nv_connection_form"):
            overrides = store.overrides
            uri = st.text_input(
                "Bolt URI",
                value=str(overrides.get("uri") or settings.uri),
                key="nv_input_uri",
                placeholder="bolt://localhost:7687",
            )
            user = st.text_input(
                "User",
                value=str(overrides.get("user") or settings.user),
                key="nv_input_user",
            )
            password = st.text_input(
                "Password",
                value=str(overrides.get("password") or ""),
                key="nv_input_password",
                type="password",
                placeholder=settings.safe_summary().get("Password", ""),
                help="Saved in this browser session only; never logged.",
            )
            database = st.text_input(
                "Database",
                value=str(overrides.get("database") or settings.database or ""),
                key="nv_input_database_form",
                placeholder="<home database>",
            )
            encrypt = st.selectbox(
                "Encryption",
                options=list(ENCRYPTION_MODES),
                index=list(ENCRYPTION_MODES).index(settings.encrypt),
                format_func=lambda mode: _ENCRYPT_LABELS.get(mode, mode),
                key="nv_input_encrypt",
                help=(
                    "A mode, not a yes/no switch. Ignored for ``bolt+s``/``neo4j+s`` URIs, "
                    "which already carry encryption."
                ),
            )
            read_only = st.checkbox(
                "Read-only (refuse writes)",
                value=bool(settings.readonly),
                key="nv_input_readonly",
                help="Screens every statement and opens sessions in READ_ACCESS.",
            )
            submitted = st.form_submit_button("Apply", type="primary")
        if st.button("Reset to environment", key="nv_input_reset", use_container_width=True):
            store.clear_overrides()
            st.rerun()
    if not submitted:
        return
    changes: dict[str, Any] = {
        "uri": uri.strip() or None,
        "user": user.strip() or None,
        "database": database.strip() or None,
        "encrypt": encrypt,
        "readonly": read_only,
    }
    if password:
        changes["password"] = password
    settings = store.apply_changes(**changes)
    store.set_probe(None)
    store.set_schema(None)
    st.sidebar.success(f"Using {settings.server_description}")
    st.rerun()


def render_sidebar(st: Any, store: Any) -> None:
    """Render the sidebar and keep the probe/schema caches warm."""
    settings = store.settings
    with st.sidebar:
        st.markdown(f"### {theme.escape(settings.app_title)}")
        st.caption(f"v{__version__} · {theme.escape(settings.server_description)}")

        if store.probe is None:
            _probe(store, st)
        st.markdown(status_badge(store.probe), unsafe_allow_html=True)
        probe = store.probe
        if probe is not None:
            for line in probe.detail_lines:
                st.caption(line)

        if not probe.ok and probe.hints:
            for hint in probe.hints:
                st.markdown(
                    f'<div class="nv-warn">{theme.escape(hint)}</div>', unsafe_allow_html=True
                )

        if st.button("Test connection", key="nv_input_test", use_container_width=True):
            _probe(store, st)
            st.rerun()

        _database_picker(st, store, settings)

        if st.button("Refresh schema", key="nv_input_schema", use_container_width=True):
            snapshot = _read_schema(store, st)
            if snapshot is not None:
                st.rerun()

        if settings.allow_browser_config:
            _credential_form(st, store, settings)
        else:
            st.caption(
                "Connection settings come from the environment "
                "(``NEO4J_ALLOW_BROWSER_CONFIG=false``)."
            )

        limits = (
            f"Nodes per graph: {settings.max_graph_nodes} · "
            f"Edges: {settings.max_graph_edges} · Depth: {settings.max_depth}"
        )
        st.caption(limits)
        st.caption(
            f"Rows per query: {settings.max_query_rows} · Timeout: {settings.query_timeout_secs}s"
        )
        st.caption(f"Graph asset: {settings.vis_asset_label}")
        if not settings.readonly:
            st.markdown(
                '<div class="nv-warn">Read-only protection is OFF - this app can write.</div>',
                unsafe_allow_html=True,
            )
        if store.errors:
            for message in store.errors:
                st.markdown(
                    f'<div class="nv-warn">{theme.escape(message)}</div>', unsafe_allow_html=True
                )
            if st.button("Dismiss errors", key="nv_input_dismiss", use_container_width=True):
                store.clear_errors()
                st.rerun()
        if st.button("Clear cached data", key="nv_input_clear", use_container_width=True):
            store.clear_data()
            st.rerun()
