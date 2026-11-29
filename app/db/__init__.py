"""Neo4j-facing layer: driver lifecycle, record coercion, schema probes, queries.

This is the **only** package that imports :mod:`neo4j`.  Everything it hands back is
plain Python (dataclasses, dicts, lists, strings) so the UI, the canvas builder and the
tests never touch driver objects - and so nothing that must not be pickled ever reaches
Streamlit session state.
"""
