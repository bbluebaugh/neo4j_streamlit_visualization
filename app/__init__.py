"""Neo4j Graph Visualizer - a read-only Streamlit explorer for Neo4j graphs.

Layering (kept deliberate so the suite runs with no database and no network):

* :mod:`app.core` - pure Python: graph model, Cypher screening, theming, HTML
  rendering.  Imports nothing from Streamlit or the Neo4j driver.
* :mod:`app.db` - the only layer that touches the driver; hands plain dataclasses
  upward, so driver objects never reach session state.
* :mod:`app.ui` and :mod:`app.main` - the only Streamlit importers.
* :mod:`app.state` - the only writer of ``st.session_state``.

Configuration is resolved identically in every deployment mode: environment
variable, then ``.streamlit/secrets.toml``, then the built-in default.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
