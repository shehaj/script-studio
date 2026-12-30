"""Script Studio: admins write transform(df) scripts that run on database tables.

DEMO ONLY. The checks below stop mistakes and simple abuse. They are not a real
sandbox, so do not connect this to sensitive data (see "Going to production").
"""

import ast
import os
import sqlite3
import sys
import threading
import traceback
from types import SimpleNamespace

import numpy as np
import pandas as pd
import streamlit as st
from streamlit_ace import st_ace

DATA_TABLES = ("sales", "customers")
SCRIPT_FILE = "<script>"

STARTER = '''def transform(df):
    # df is a copy of the table you picked. pd and np are already available.
    result = df[df["region"] == "North"]
    return result
'''


# ---------------------------------------------------------------- database ---

@st.cache_resource
def get_db():
    """One in-memory database shared by all visitors. Resets when the app restarts."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    pd.DataFrame(
        {
            "order_id": range(1, 9),
            "customer_id": [1, 2, 3, 1, 4, 5, 2, 3],
            "region": ["North", "South", "East", "North", "West", "North", "South", "East"],
            "product": ["Laptop", "Phone", "Laptop", "Mouse", "Phone", "Laptop", "Mouse", "Phone"],
            "quantity": [1, 2, 1, 5, 1, 2, 10, 3],
            "unit_price": [1200.0, 650.0, 1150.0, 25.0, 700.0, 1180.0, 22.5, 640.0],
            "order_date": ["2026-01-05", "2026-01-09", "2026-02-02", "2026-02-14",
                           "2026-03-01", "2026-03-08", "2026-03-20", "2026-04-02"],
        }
    ).to_sql("sales", conn, index=False)
    pd.DataFrame(
        {
            "customer_id": range(1, 6),
            "name": ["Acme", "Globex", "Initech", "Umbra", "Hooli"],
            "region": ["North", "South", "East", "West", "North"],
            "segment": ["Enterprise", "SMB", "SMB", "Startup", "Enterprise"],
            "signup_date": ["2024-03-11", "2024-07-22", "2025-01-15", "2025-06-30", "2025-11-04"],
        }
    ).to_sql("customers", conn, index=False)
    conn.execute(
        "CREATE TABLE scripts (name TEXT PRIMARY KEY, target_table TEXT NOT NULL, code TEXT NOT NULL)"
    )
    conn.commit()
    return conn, threading.Lock()


def load_table(table):
    if table not in DATA_TABLES:  # table names can't be SQL parameters, so allowlist them
        raise ValueError(f"Unknown table: {table}")
    conn, lock = get_db()
    with lock:
        return pd.read_sql_query(f'SELECT * FROM "{table}"', conn)


def list_scripts():
    conn, lock = get_db()
    with lock:
        return conn.execute("SELECT name, target_table, code FROM scripts ORDER BY name").fetchall()


def save_script(name, table, code, overwrite):
    """Return False if the name is taken and overwrite is off."""
    conn, lock = get_db()
    verb = "INSERT OR REPLACE" if overwrite else "INSERT OR IGNORE"
    with lock, conn:
        cur = conn.execute(f"{verb} INTO scripts VALUES (?, ?, ?)", (name, table, code))
        return cur.rowcount > 0


# ----------------------------------------------------------- script safety ---

class ScriptError(Exception):
    """A problem with the script, worded for the admin."""


SAFE_BUILTINS = {
    f.__name__: f
    for f in (abs, all, any, bool, dict, enumerate, filter, float, int, isinstance, len, list,
              map, max, min, range, reversed, round, set, sorted, str, sum, tuple, zip,
              Exception, IndexError, KeyError, TypeError, ValueError, ZeroDivisionError)
}

BLOCKED_NAMES = {
    "breakpoint", "compile", "delattr", "dir", "eval", "exec", "getattr", "globals", "input",
    "locals", "memoryview", "object", "open", "print", "setattr", "super", "type", "vars",
}

# pandas methods starting with "to_" mostly write files, so only these are allowed.
ALLOWED_TO = {
    "to_datetime", "to_dict", "to_frame", "to_list", "to_numeric", "to_numpy", "to_period",
    "to_pydatetime", "to_timedelta", "to_timestamp",
}

BLOCKED_ATTRS = {
    "eval", "query", "style", "plot", "hist", "boxplot",         # run code or draw
    "format", "format_map",                                      # can reach dunders via strings
    "ctypes", "dump", "dumps", "tofile",                         # numpy memory and files
    "gi_frame", "gi_code", "cr_frame", "cr_code", "ag_frame", "ag_code",
    "tb_frame", "tb_next", "f_back", "f_builtins", "f_code", "f_globals", "f_locals",
}

ASSIGNABLE_ATTRS = {"columns", "index", "name", "names"}


def safe_modules():
    """Small pd and np stand-ins. The real modules expose file, network and OS access."""
    # Wrapped so scripts can't reach (and modify) the real classes.
    safe_pd = SimpleNamespace(
        DataFrame=lambda *a, **k: pd.DataFrame(*a, **k),
        Series=lambda *a, **k: pd.Series(*a, **k),
        NA=pd.NA,
        NaT=pd.NaT,
        **{n: getattr(pd, n) for n in (
            "concat", "crosstab", "cut", "date_range", "get_dummies", "isna", "melt", "merge",
            "notna", "pivot_table", "qcut", "to_datetime", "to_numeric", "to_timedelta",
            "Timedelta", "Timestamp")},
    )
    safe_np = SimpleNamespace(**{n: getattr(np, n) for n in (
        "abs", "arange", "array", "ceil", "clip", "exp", "floor", "inf", "isnan", "log", "log10",
        "log1p", "maximum", "mean", "median", "minimum", "nan", "percentile", "round", "select",
        "sqrt", "std", "sum", "where", "zeros", "ones")})
    return safe_pd, safe_np


def check_script(code):
    """Reject disallowed code before anything runs. Returns the compiled script."""
    try:
        tree = ast.parse(code, filename=SCRIPT_FILE)
    except SyntaxError as e:
        where = f" on line {e.lineno}" if e.lineno else ""
        raise ScriptError(f"Syntax error{where}: {e.msg}") from None
    except (ValueError, RecursionError, MemoryError):
        raise ScriptError("The script could not be parsed.") from None

    def reject(node, message):
        raise ScriptError(f"Line {node.lineno}: {message}")

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            reject(node, "imports are not allowed. pd and np are already available.")
        if isinstance(node, (ast.ClassDef, ast.Match, ast.AsyncFunctionDef)):
            reject(node, "classes, match statements and async functions are not allowed.")
        if isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in BLOCKED_NAMES:
                reject(node, f"`{node.id}` is not allowed.")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            # df.apply("name") calls methods by name, so text can reach dunders too.
            reject(node, "text containing a double underscore is not allowed.")
        if isinstance(node, ast.Attribute):
            attr = node.attr
            if attr.startswith("_"):
                reject(node, f"private attribute `.{attr}` is not allowed.")
            if (attr in BLOCKED_ATTRS or attr.startswith("read_")
                    or (attr.startswith("to_") and attr not in ALLOWED_TO)):
                reject(node, f'`.{attr}` is not allowed. If it is a column, use df["{attr}"].')
            if not isinstance(node.ctx, ast.Load) and attr not in ASSIGNABLE_ATTRS:
                reject(node, f'can\'t assign to `.{attr}`. For a column, use df["{attr}"] = ...')

    func = next((n for n in reversed(tree.body)
                 if isinstance(n, ast.FunctionDef) and n.name == "transform"), None)
    if func is None:
        raise ScriptError("The script must define a function called `transform(df)`.")
    a = func.args
    required = len(a.posonlyargs) + len(a.args) - len(a.defaults)
    if required != 1 or any(d is None for d in a.kw_defaults):
        raise ScriptError("`transform` must take exactly one argument: `transform(df)`.")

    try:
        return compile(tree, SCRIPT_FILE, "exec")
    except (SyntaxError, ValueError, RecursionError) as e:
        raise ScriptError(f"The script could not be compiled: {e}") from None


@st.cache_resource
def install_guard():
    """Second layer: while a script runs, block file writes, network and processes.

    It catches indirect routes the code check can't see, such as df.apply("to_" + "csv").
    """
    state = threading.local()
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    blocked = ("socket.", "subprocess.", "shutil.", "sqlite3.", "os.system", "os.exec", "os.fork",
               "os.posix_spawn", "os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.putenv",
               "os.chmod", "os.link", "os.symlink", "os.truncate")

    def hook(event, args):
        if not getattr(state, "active", False):
            return
        if event.startswith(blocked) or (event == "open" and (args[2] or 0) & write_flags):
            raise PermissionError("scripts can't write files, use the network or start programs")

    sys.addaudithook(hook)
    return state


def explain(error):
    """Turn a script's exception into one readable line, with its line number."""
    lines = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == SCRIPT_FILE]
    where = f" (line {lines[-1]})" if lines else ""
    if isinstance(error, KeyError):
        return f"Column or key not found: {error}{where}"
    if isinstance(error, AttributeError) and isinstance(error.obj, SimpleNamespace):
        return f"`{error.name}` is not in the allowed part of pandas/numpy{where}"
    return f"{type(error).__name__}: {error}{where}"


def run_script(code, df):
    """Check the script, run it on a copy of df, and return the resulting DataFrame."""
    compiled = check_script(code)
    safe_pd, safe_np = safe_modules()
    env = {"__builtins__": dict(SAFE_BUILTINS), "pd": safe_pd, "np": safe_np}
    guard = install_guard()
    guard.active = True
    try:
        exec(compiled, env)
        result = env["transform"](df.copy(deep=True))
    except Exception as e:
        raise ScriptError(explain(e)) from None
    finally:
        guard.active = False
    if not isinstance(result, pd.DataFrame):
        hint = " Did you forget `return`?" if result is None else ""
        raise ScriptError(f"`transform` must return a DataFrame, but it returned {type(result).__name__}.{hint}")
    return result


# ---------------------------------------------------------------------- UI ---

def run_and_store(key, code, table):
    """Keep the outcome in session state so it stays visible across reruns."""
    try:
        outcome = {"df": run_script(code, load_table(table))}
    except ScriptError as e:
        outcome = {"error": str(e)}
    st.session_state[key] = {**outcome, "code": code, "table": table}


def show_result(key, code, table):
    result = st.session_state.get(key)
    if not result:
        return
    if (result["code"], result["table"]) != (code, table):
        st.caption("The script or table changed since the last run. Run it again to see the result.")
        return
    if "error" in result:
        st.error(result["error"])
        return
    df = result["df"]
    st.success(f"It worked: {len(df)} rows, {len(df.columns)} columns. Nothing was written to the database.")
    try:
        st.dataframe(df.head(200))
    except Exception:  # e.g. duplicate column names or mixed types
        st.warning("This result can't be shown as an interactive table, so here it is as text.")
        st.text(df.head(200).to_string())
    if len(df) > 200:
        st.caption("Showing the first 200 rows.")


def write_tab():
    table = st.selectbox("Target table", DATA_TABLES)
    df = load_table(table)
    st.caption("Columns: " + ", ".join(f"`{c}`" for c in df.columns))
    st.dataframe(df.head(5), hide_index=True)

    st.markdown("**Script**")
    code = st_ace(value=STARTER, language="python", theme="tomorrow_night", height=260,
                  tab_size=4, auto_update=True, key="editor")

    if st.button("Test script", type="primary"):
        run_and_store("test_result", code, table)
    show_result("test_result", code, table)

    with st.form("save"):
        name = st.text_input("Script name", max_chars=60, placeholder="North region only").strip()
        overwrite = st.checkbox("Replace if this name already exists")
        submitted = st.form_submit_button("Save script")
    if submitted:
        if not name:
            st.error("Give the script a name first.")
            return
        try:
            check_script(code)
        except ScriptError as e:
            st.error(f"Not saved. {e}")
            return
        if save_script(name, table, code, overwrite):
            st.success(f"Saved “{name}”. Find it in the Saved scripts tab.")
        else:
            st.error(f"“{name}” already exists. Pick another name or tick the replace box.")


def saved_tab():
    scripts = list_scripts()
    if not scripts:
        st.info("No saved scripts yet. Write one in the first tab.")
    for name, table, code in scripts:
        key = f"run_{name}"
        with st.expander(f"{name}  ·  {table}", expanded=key in st.session_state):
            st.code(code, language="python")
            if st.button("Run", key=f"button_{name}"):
                run_and_store(key, code, table)
            show_result(key, code, table)


PRODUCTION_NOTES = """
**This demo is not a secure sandbox.** Scripts run inside the app's own process. The checks stop
mistakes and simple abuse, but a determined person could get around them, and an endless loop
will hang the app. Before using sensitive data, add:

- **RestrictedPython**: a maintained library that compiles Python to a restricted subset. Use it
  instead of the hand-written checks here. It is one layer, not the whole defence.
- **A separate process or container per run**: no network, no credentials, read-only disk,
  non-root user. The app sends in the data and gets back only the result. This is the layer that
  really protects you.
- **Time and memory limits**: enforced from outside, so a stuck script is killed.
- **An audit log**: who wrote, changed and ran each script, on which table, when, and the outcome.
  Keep it append-only.

You also need **login with an admin role**, a persistent database, and ideally a second person to
approve each script. This demo has none of these.
"""


def main():
    st.set_page_config(page_title="Script Studio", page_icon="🧪", layout="wide")
    st.title("Script Studio")
    st.caption("Write Python scripts that transform database tables. Demo with sample data. "
               "Saved scripts are shared by all visitors and reset when the app restarts.")
    write, saved, production = st.tabs(["Write a script", "Saved scripts", "Going to production"])
    with write:
        write_tab()
    with saved:
        saved_tab()
    with production:
        st.markdown(PRODUCTION_NOTES)


if __name__ == "__main__":
    main()
