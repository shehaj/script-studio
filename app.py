"""KPI Studio: admins write, version and record KPI formulas in Python, without a redeploy.

DEMO ONLY. The checks below stop mistakes and simple abuse. They are not a real
sandbox, so do not connect this to sensitive data (see the "Phase 2" tab).
"""

import ast
import difflib
import json
import os
import sqlite3
import sys
import threading
import traceback
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st
from streamlit_ace import st_ace

DATA_TABLES = ("sales", "customers")
SCRIPT_FILE = "<script>"
NEW = "➕ New formula"
CHART_COLOR = "#257de0"  # readable on light and dark backgrounds

STARTER = '''def transform(df):
    # One table: use df. Several tables: rename df to tables, then use tables["sales"].
    # Return a number for a KPI, or a DataFrame for a table. pd and np are available.
    completed = df[df["status"] == "completed"]
    return (completed["quantity"] * completed["unit_price"]).sum()
'''


# ------------------------------------------------------------- sample data ---

REVENUE_V1 = '''def transform(df):
    df["order_date"] = pd.to_datetime(df["order_date"])
    start = df["order_date"].max() - pd.Timedelta(days=30)
    recent = df[df["order_date"] > start]
    return (recent["quantity"] * recent["unit_price"]).sum()
'''

REVENUE_V2 = '''def transform(df):
    df = df[df["status"] == "completed"].copy()
    df["order_date"] = pd.to_datetime(df["order_date"])
    start = df["order_date"].max() - pd.Timedelta(days=30)
    recent = df[df["order_date"] > start]
    return (recent["quantity"] * recent["unit_price"]).sum()
'''

REFUND_RATE = '''def transform(df):
    refunded = (df["status"] == "refunded").sum()
    return refunded / len(df) * 100
'''

ENTERPRISE_SHARE = '''def transform(tables):
    df = tables["sales"].merge(tables["customers"], on="customer_id")
    df["total"] = df["quantity"] * df["unit_price"]
    enterprise = df[df["segment"] == "Enterprise"]["total"].sum()
    return enterprise / df["total"].sum() * 100
'''

REVENUE_BY_CUSTOMER = '''def transform(tables):
    df = tables["sales"].merge(tables["customers"], on="customer_id")
    df["revenue"] = df["quantity"] * df["unit_price"]
    result = df.groupby(["name", "segment"], as_index=False)["revenue"].sum()
    return result.sort_values("revenue", ascending=False)
'''

# name, unit, tables, [(weeks ago, author, note, code), ...]
SAMPLE_FORMULAS = [
    ("Revenue, last 30 days", "€", ["sales"], [
        (13, "Ana", "First version", REVENUE_V1),
        (5, "Marco", "Leave out refunded orders", REVENUE_V2)]),
    ("Refund rate", "%", ["sales"], [(13, "Ana", "First version", REFUND_RATE)]),
    ("Enterprise share of revenue", "%", ["sales", "customers"], [
        (13, "Marco", "First version", ENTERPRISE_SHARE)]),
    ("Revenue by customer", "", ["sales", "customers"], [
        (10, "Ana", "First version", REVENUE_BY_CUSTOMER)]),
]


def sample_tables(today):
    rng = np.random.default_rng(7)
    customers = pd.DataFrame({
        "customer_id": range(1, 9),
        "name": ["Acme", "Globex", "Initech", "Umbra", "Hooli", "Vandelay", "Stark", "Wonka"],
        "region": ["North", "South", "East", "West", "North", "South", "East", "West"],
        "segment": ["Enterprise", "SMB", "SMB", "Startup", "Enterprise", "SMB", "Startup", "SMB"],
    })
    n = 400
    days_ago = np.sort(rng.integers(0, 180, n))[::-1]
    prices = {"Laptop": 1200.0, "Phone": 650.0, "Monitor": 280.0, "Mouse": 25.0}
    products = rng.choice(list(prices), n)
    customer_ids = rng.integers(1, 9, n)
    sales = pd.DataFrame({
        "order_id": range(1, n + 1),
        "customer_id": customer_ids,
        "region": customers["region"].to_numpy()[customer_ids - 1],
        "product": products,
        "quantity": rng.integers(1, 6, n),
        "unit_price": [prices[p] for p in products],
        "status": rng.choice(["completed", "refunded"], n, p=[0.88, 0.12]),
        "order_date": [(today - timedelta(days=int(d))).strftime("%Y-%m-%d") for d in days_ago],
    })
    return {"sales": sales, "customers": customers}


# ---------------------------------------------------------------- database ---

def stamp(when):
    return when.strftime("%Y-%m-%d %H:%M")


def now():
    return stamp(datetime.now(timezone.utc))


@st.cache_resource(show_spinner="Preparing the sample data...")
def get_db():
    """One in-memory database shared by all visitors. Resets when the app restarts."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.executescript("""
        CREATE TABLE scripts (
            name TEXT, version INTEGER, unit TEXT, kind TEXT, target_tables TEXT, code TEXT,
            author TEXT, note TEXT, created_at TEXT, PRIMARY KEY (name, version));
        CREATE TABLE kpi_values (
            id INTEGER PRIMARY KEY, name TEXT, version INTEGER, value REAL,
            recorded_by TEXT, recorded_at TEXT);
    """)
    today = datetime.now(timezone.utc)
    data = sample_tables(today)
    for name, df in data.items():
        df.to_sql(name, conn, index=False)

    # Sample history: each week's value is really computed, with the formula version in use
    # that week and only the orders that existed by then.
    for name, unit, tables, versions in SAMPLE_FORMULAS:
        kind = "number" if unit else "table"
        for i, (weeks, author, note, code) in enumerate(versions, start=1):
            conn.execute("INSERT INTO scripts VALUES (?,?,?,?,?,?,?,?,?)",
                         (name, i, unit, kind, json.dumps(tables), code, author, note,
                          stamp(today - timedelta(weeks=weeks, hours=2))))
        if kind == "table":
            continue
        for week in range(12, -1, -1):
            day = today - timedelta(weeks=week)
            version, code = [(i, v[3]) for i, v in enumerate(versions, start=1) if v[0] >= week][-1]
            known = data["sales"][data["sales"]["order_date"] <= day.strftime("%Y-%m-%d")]
            so_far = {t: known if t == "sales" else data[t] for t in tables}
            conn.execute(
                "INSERT INTO kpi_values (name, version, value, recorded_by, recorded_at) VALUES (?,?,?,?,?)",
                (name, version, run_script(code, so_far), "sample data", stamp(day)))
    conn.commit()
    return conn, threading.Lock()


def query(sql, params=()):
    conn, lock = get_db()
    with lock:
        return pd.read_sql_query(sql, conn, params=params)


def load_tables(names):
    unknown = [n for n in names if n not in DATA_TABLES]
    if unknown:  # table names can't be SQL parameters, so allowlist them
        raise ValueError(f"Unknown table: {unknown[0]}")
    return {n: query(f'SELECT * FROM "{n}"') for n in names}


def get_versions(name):
    """All versions of a formula, newest first."""
    rows = query("SELECT * FROM scripts WHERE name = ? ORDER BY version DESC", (name,)).to_dict("records")
    for row in rows:
        row["tables"] = json.loads(row["target_tables"])
    return rows


def latest_formulas():
    names = query("SELECT name FROM scripts GROUP BY name ORDER BY MIN(rowid)")["name"]
    return [get_versions(n)[0] for n in names]


def save_version(name, base_version, unit, kind, tables, code, author, note):
    """Add version base_version + 1. Returns it, or None if someone else saved first."""
    conn, lock = get_db()
    with lock, conn:
        current = conn.execute("SELECT MAX(version) FROM scripts WHERE name = ?", (name,)).fetchone()[0] or 0
        if current != base_version:
            return None
        conn.execute("INSERT INTO scripts VALUES (?,?,?,?,?,?,?,?,?)",
                     (name, current + 1, unit, kind, json.dumps(tables), code, author, note, now()))
        return current + 1


def record_value(name, version, value, author):
    conn, lock = get_db()
    with lock, conn:
        conn.execute(
            "INSERT INTO kpi_values (name, version, value, recorded_by, recorded_at) VALUES (?,?,?,?,?)",
            (name, version, value, author, now()))


def get_values(name):
    return query("SELECT recorded_at, value, version, recorded_by FROM kpi_values WHERE name = ? ORDER BY id",
                 (name,))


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
    """Reject disallowed code before anything runs.

    Returns the compiled script and whether it asks for all tables (`transform(tables)`).
    """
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
        raise ScriptError("The script must define a function called `transform(df)` or `transform(tables)`.")
    a = func.args
    required = len(a.posonlyargs) + len(a.args) - len(a.defaults)
    if required != 1 or any(d is None for d in a.kw_defaults):
        raise ScriptError("`transform` must take exactly one argument: `df` or `tables`.")
    wants_tables = (a.posonlyargs + a.args)[0].arg == "tables"

    try:
        return compile(tree, SCRIPT_FILE, "exec"), wants_tables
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


def run_script(code, data):
    """Run a script on copies of the given {table name: DataFrame}. Returns a float or a DataFrame."""
    compiled, wants_tables = check_script(code)
    if not wants_tables and len(data) != 1:
        raise ScriptError("You picked several tables, so the function must be `transform(tables)`. "
                          'Then use tables["sales"], tables["customers"] and so on.')
    copies = {name: df.copy(deep=True) for name, df in data.items()}
    argument = copies if wants_tables else next(iter(copies.values()))

    safe_pd, safe_np = safe_modules()
    env = {"__builtins__": dict(SAFE_BUILTINS), "pd": safe_pd, "np": safe_np}
    guard = install_guard()
    guard.active = True
    try:
        exec(compiled, env)
        result = env["transform"](argument)
    except Exception as e:
        raise ScriptError(explain(e)) from None
    finally:
        guard.active = False

    if isinstance(result, pd.DataFrame):
        return result
    if isinstance(result, (int, float, np.integer, np.floating)) and not isinstance(result, bool):
        if not np.isfinite(result):
            raise ScriptError("The result is not a usable number (empty or infinite). "
                              "Check for a division by zero or a filter that matches nothing.")
        return float(result)
    hint = " Did you forget `return`?" if result is None else ""
    raise ScriptError(f"`transform` must return a number or a DataFrame, "
                      f"but it returned {type(result).__name__}.{hint}")


# ---------------------------------------------------------------------- UI ---

def fmt(value, unit=""):
    text = f"{value:,.0f}" if abs(value) >= 1000 else f"{value:,.2f}"
    return f"{text} {unit}".strip()


def flash(message):
    """Show a message after the rerun that follows a save."""
    st.session_state["flash"] = message


def need_name(author):
    if not author:
        st.error("Fill in **Your name** at the top of the page first, so the history shows who did this.")
    return bool(author)


def show_table(df):
    try:
        st.dataframe(df.head(200), hide_index=True)
    except Exception:  # e.g. duplicate column names or mixed types
        st.warning("This result can't be shown as an interactive table, so here it is as text.")
        st.text(df.head(200).to_string())
    if len(df) > 200:
        st.caption(f"Showing the first 200 of {len(df)} rows.")


def kpi_chart(values, unit):
    """Value over time, with a marker where the formula version changed."""
    df = values.assign(recorded_at=pd.to_datetime(values["recorded_at"]),
                       formula="v" + values["version"].astype(str),
                       shown=[fmt(v, unit) for v in values["value"]])
    changes = df[df["version"] != df["version"].shift()].iloc[1:]
    x = alt.X("recorded_at:T", title=None, axis=alt.Axis(grid=False, format="%d %b", tickCount=5))
    y = alt.Y("value:Q", title=unit, scale=alt.Scale(zero=False, padding=12), axis=alt.Axis(tickCount=4))
    tooltip = [alt.Tooltip("recorded_at:T", title="Date", format="%d %b %Y"),
               alt.Tooltip("shown:N", title="Value"),
               alt.Tooltip("formula:N", title="Formula"),
               alt.Tooltip("recorded_by:N", title="Recorded by")]
    line = alt.Chart(df).mark_line(color=CHART_COLOR, strokeWidth=2).encode(x=x, y=y)
    points = alt.Chart(df).mark_circle(color=CHART_COLOR, size=64, opacity=1).encode(x=x, y=y, tooltip=tooltip)
    hover = alt.Chart(df).mark_circle(size=500, opacity=0).encode(x=x, y=y, tooltip=tooltip)
    rule = alt.Chart(changes).mark_rule(color="#898781", strokeDash=[4, 4]).encode(x=x)
    label = alt.Chart(changes).mark_text(color="#898781", align="left", dx=5, baseline="top").encode(
        x=x, y=alt.value(0), text="label:N").transform_calculate(label="'formula ' + datum.formula")
    st.altair_chart((rule + line + points + label + hover).properties(height=190))


def kpi_card(formula, author):
    name, version, unit = formula["name"], formula["version"], formula["unit"]
    values = get_values(name)
    with st.container(border=True):
        left, right = st.columns([1, 2])
        with left:
            if values.empty:
                st.metric(name, "–")
                st.caption(f"Formula v{version}. No value recorded yet.")
            else:
                last = values.iloc[-1]
                st.metric(name, fmt(last["value"], unit))
                st.caption(f"Formula v{last['version']} · {last['recorded_at']} UTC · {last['recorded_by']}")
                if last["version"] != version:
                    st.warning(f"The formula is now v{version}. Record a new value to use it.")
            if st.button("Record value now", key=f"record_{name}") and need_name(author):
                try:
                    value = run_script(formula["code"], load_tables(formula["tables"]))
                    if not isinstance(value, float):
                        raise ScriptError("The formula returned a table instead of a number.")
                except ScriptError as e:
                    st.error(str(e))
                else:
                    record_value(name, version, value, author)
                    flash(f"Recorded {name}: {fmt(value, unit)} with formula v{version}.")
                    st.rerun()
        with right:
            if len(values) > 1:
                kpi_chart(values, unit)
            else:
                st.caption("The chart appears after two recorded values.")


def kpi_tab(author):
    formulas = latest_formulas()
    for formula in formulas:
        if formula["kind"] == "number":
            kpi_card(formula, author)

    tables = [f for f in formulas if f["kind"] == "table"]
    if tables:
        st.subheader("Table reports")
        st.caption("These formulas return a table. Results are only shown, not stored.")
    for formula in tables:
        with st.container(border=True):
            st.markdown(f"**{formula['name']}** · v{formula['version']}")
            key = f"report_{formula['name']}"
            if st.button("Run", key=f"button_{key}"):
                try:
                    result = run_script(formula["code"], load_tables(formula["tables"]))
                except ScriptError as e:
                    result = str(e)
                st.session_state[key] = (formula["version"], result)
            version, result = st.session_state.get(key, (None, None))
            if version == formula["version"]:
                st.error(result) if isinstance(result, str) else show_table(result)


def show_test(outcome, current, unit):
    """Show a test result and, for a KPI, how it compares with the formula in use."""
    if "error" in outcome:
        st.error(outcome["error"])
        return
    result = outcome["result"]
    if isinstance(result, pd.DataFrame):
        st.success(f"It worked: {len(result)} rows, {len(result.columns)} columns. Nothing was saved.")
        show_table(result)
        return
    st.success("It worked. Nothing was saved.")
    if not current or current["kind"] != "number":
        st.metric("Result", fmt(result, unit))
        return
    try:
        old = run_script(current["code"], load_tables(current["tables"]))
    except ScriptError as e:
        st.metric("Result", fmt(result, unit))
        st.caption(f"The current formula fails, so there is nothing to compare with. {e}")
        return
    before, after = st.columns(2)
    before.metric(f"Current formula (v{current['version']})", fmt(old, unit))
    change = f"{(result - old) / abs(old):+.1%}" if old else None
    after.metric("Your formula, same data", fmt(result, unit), delta=change, delta_color="off")


def edit_tab(author):
    state = st.session_state
    if "open_next" in state:  # set after a save, before the dropdown is drawn
        state["choice"] = state.pop("open_next")
    names = [f["name"] for f in latest_formulas()]
    choice = st.selectbox("Formula", [NEW, *names], key="choice")

    # Keep the version that was opened, so someone else's save can't replace a draft.
    if state.get("opened", (None,))[0] != choice:
        state["opened"] = (choice, None if choice == NEW else get_versions(choice)[0])
        state["draft_id"] = state.get("draft_id", 0) + 1
        state.pop("test", None)
    current = state["opened"][1]
    draft = state["draft_id"]
    if current and get_versions(choice)[0]["version"] != current["version"]:
        st.warning(f"Someone saved a newer version while you had v{current['version']} open.")
        if st.button("Load the newest version (discards your changes)"):
            state.pop("opened")
            st.rerun()

    tables = st.multiselect("Tables the formula can use", DATA_TABLES,
                            default=current["tables"] if current else ["sales"], key=f"tables_{draft}")
    if not tables:
        st.info("Pick at least one table.")
        return
    for (name, df), column in zip(load_tables(tables).items(), st.columns(len(tables))):
        with column:
            st.caption(f"**{name}**: " + ", ".join(f"`{c}`" for c in df.columns))
            st.dataframe(df.head(3), hide_index=True)

    code = st_ace(value=current["code"] if current else STARTER, language="python",
                  theme="tomorrow_night", height=260, tab_size=4, auto_update=True, key=f"editor_{draft}")
    unit = st.text_input("Unit (optional)", value=current["unit"] if current else "", max_chars=10,
                         placeholder="€, %, days", key=f"unit_{draft}").strip()

    if st.button("Test formula", type="primary"):
        try:
            state["test"] = {"result": run_script(code, load_tables(tables))}
        except ScriptError as e:
            state["test"] = {"error": str(e)}
        state["test"]["input"] = (code, tables)
    if "test" in state:
        if state["test"]["input"] == (code, tables):
            show_test(state["test"], current, unit)
        else:
            st.caption("The formula or tables changed since the last test. Test again to see the result.")

    with st.form(f"save_{draft}"):
        name = choice if current else st.text_input("Formula name", max_chars=60,
                                                    placeholder="Average order value").strip()
        note = st.text_input("What changed and why?", max_chars=200,
                             placeholder="Leave out refunded orders").strip()
        submitted = st.form_submit_button(f"Save as v{current['version'] + 1}" if current else "Save formula")
    if not submitted or not need_name(author):
        return
    if not name or not note:
        st.error("Fill in the name and the note first." if not current else "Add a short note first.")
        return
    if not current and name.lower() in [n.lower() for n in [NEW, *names]]:
        st.error(f"“{name}” already exists. Pick it in the dropdown to change it, or use another name.")
        return
    if current and (code, tables, unit) == (current["code"], current["tables"], current["unit"]):
        st.info("Nothing changed, so there is nothing to save.")
        return
    try:
        result = run_script(code, load_tables(tables))
    except ScriptError as e:
        st.error(f"Not saved, because the formula doesn't work yet. {e}")
        return
    kind = "table" if isinstance(result, pd.DataFrame) else "number"
    if current and kind != current["kind"]:
        st.error(f"Not saved. This formula used to return a {current['kind']} and now returns a {kind}. "
                 "Save it as a new formula instead.")
        return
    version = save_version(name, current["version"] if current else 0, unit, kind, tables, code, author, note)
    if version is None:
        st.error("Not saved, because someone else saved a newer version first. Copy your code, then reload.")
        return
    state.pop("opened")
    state["open_next"] = name
    flash(f"Saved {name} v{version}." + (" Record a value on the KPIs tab to use it." if kind == "number" else ""))
    st.rerun()


def history_tab(author):
    name = st.selectbox("Show history for", [f["name"] for f in latest_formulas()])
    versions = get_versions(name)
    latest = versions[0]

    st.subheader("Formula versions")
    for i, v in enumerate(versions):
        title = f"v{v['version']} · {v['created_at']} UTC · {v['author']} · {v['note']}"
        with st.expander(title + ("  (current)" if i == 0 else ""), expanded=i == 0):
            st.caption("Tables: " + ", ".join(v["tables"]) + (f" · Unit: {v['unit']}" if v["unit"] else ""))
            if i + 1 < len(versions):
                diff = list(difflib.unified_diff(versions[i + 1]["code"].splitlines(),
                                                 v["code"].splitlines(), n=100, lineterm=""))[3:]
                st.markdown(f"**Changes since v{versions[i + 1]['version']}**")
                st.code("\n".join(diff) or "The code is the same.", language="diff")
            st.markdown("**Full formula**")
            st.code(v["code"], language="python")
            if i > 0 and st.button(f"Restore v{v['version']}", key=f"restore_{name}_{v['version']}"):
                if need_name(author):
                    new = save_version(name, latest["version"], v["unit"], v["kind"], v["tables"],
                                       v["code"], author, f"Restored v{v['version']}")
                    if new is None:
                        st.error("Someone else just saved a newer version. Check it, then try again.")
                    else:
                        if st.session_state.get("opened", (None,))[0] == name:
                            st.session_state.pop("opened")
                        flash(f"Restored v{v['version']} of {name} as v{new}. Nothing was deleted.")
                        st.rerun()

    if latest["kind"] == "number":
        st.subheader("Recorded values")
        values = get_values(name).iloc[::-1]
        st.dataframe(
            pd.DataFrame({"Date (UTC)": values["recorded_at"],
                          "Value": [fmt(x, latest["unit"]) for x in values["value"]],
                          "Formula": "v" + values["version"].astype(str),
                          "Recorded by": values["recorded_by"]}), hide_index=True)


PHASE_2 = """
**This demo is not a secure sandbox.** Formulas run inside the app's own process. The checks stop
mistakes and simple abuse, but a determined person could get around them, and an endless loop
will hang the app. Use it with sample data only. Before real data, add:

- **A separate process or container per run**: no network, no credentials, read-only disk. The app
  sends in the data and gets back only the result. This is the layer that really protects you.
- **Time and memory limits**: enforced from outside, so a stuck formula is killed.
- **RestrictedPython**: a maintained library that limits what Python code can do. Use it instead of
  the hand-written checks here. It is one layer, not the whole defence.
- **Login with an admin role**: names are only typed in today, so they prove nothing.
- **An audit log**: who wrote, changed and ran what, on which tables, and when. Append-only.
- **PostgreSQL**: today everything resets when the app restarts.
- **A scheduler**: records KPI values every night, so nobody has to click.
- **Connectors**: bring in data from the company's other software. These hold passwords, so they
  belong in Git and are written by developers, not in the formula editor.
"""


def main():
    st.set_page_config(page_title="KPI Studio", page_icon="📈", layout="wide")
    title, who = st.columns([3, 1], vertical_alignment="bottom")
    title.title("KPI Studio")
    author = who.text_input("Your name", max_chars=40, placeholder="Shown in the history").strip()
    st.caption("Change KPI formulas in Python and keep track of every version and value. "
               "Demo with made-up data, shared by all visitors. It resets when the app restarts.")
    if "flash" in st.session_state:
        st.toast(st.session_state.pop("flash"), icon="✅", duration="long")
    kpis, edit, history, phase_2 = st.tabs(["KPIs", "Edit formulas", "History", "Phase 2"], key="tabs")
    with kpis:
        kpi_tab(author)
    with edit:
        edit_tab(author)
    with history:
        history_tab(author)
    with phase_2:
        st.markdown(PHASE_2)


if __name__ == "__main__":
    main()
