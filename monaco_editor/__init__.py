"""Microsoft's Monaco editor (the one in VS Code) as a Streamlit component.

The files in static/ are built from the official npm package by src/build.mjs.
"""

from pathlib import Path

import streamlit.components.v1 as components

_component = components.declare_component("monaco_editor", path=Path(__file__).parent / "static")


def monaco_editor(value, tables, problem=None, height=280, key=None):
    """Show the editor and return the current code.

    value: the starting code. Later changes to it are ignored, so use a new key to load other code.
    tables: {table name: [column names]} for autocomplete.
    problem: {"line": int, "message": str} to underline, or None.
    """
    return _component(value=value, tables=tables, problem=problem, height=height, key=key, default=value)
