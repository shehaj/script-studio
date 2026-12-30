"""KPI Studio: admins write, version and record KPI formulas in Python, without a redeploy.

DEMO ONLY, with made-up data. Formulas run through sandbox.py. See the "Phase 2" tab for what
is still needed before connecting real data.
"""

import difflib
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

from monaco_editor import monaco_editor
from sandbox import (PREVIEW_ROWS, ScriptError, TableResult, check_script, run_formula,
                     run_jobs)

DATA_TABLES = ("sales", "customers")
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
    jobs, rows = [], []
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
            jobs.append((code, so_far))
            rows.append((name, version, stamp(day)))
    for (name, version, day), value in zip(rows, run_jobs(jobs, time_limit=60)):
        if isinstance(value, ScriptError):
            raise value
        conn.execute(
            "INSERT INTO kpi_values (name, version, value, recorded_by, recorded_at) VALUES (?,?,?,?,?)",
            (name, version, value, "sample data", day))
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


def show_table(table):
    st.dataframe(table.preview, hide_index=True)
    if table.rows > PREVIEW_ROWS:
        st.caption(f"Showing the first {PREVIEW_ROWS} of {table.rows} rows.")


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
                    value = run_formula(formula["code"], load_tables(formula["tables"]))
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
                    result = run_formula(formula["code"], load_tables(formula["tables"]))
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
    if isinstance(result, TableResult):
        st.success(f"It worked: {result.rows} rows, {result.columns} columns. Nothing was saved.")
        show_table(result)
        return
    st.success("It worked. Nothing was saved.")
    if not current or current["kind"] != "number":
        st.metric("Result", fmt(result, unit))
        return
    try:
        old = run_formula(current["code"], load_tables(current["tables"]))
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
    data = load_tables(tables)
    for (name, df), column in zip(data.items(), st.columns(len(tables))):
        with column:
            st.caption(f"**{name}**: " + ", ".join(f"`{c}`" for c in df.columns))
            st.dataframe(df.head(3), hide_index=True)

    # The editor's latest code is already in session state, so problems show while typing.
    editor_key = f"editor_{draft}"
    start = current["code"] if current else STARTER
    problem = None
    try:
        check_script(state.get(editor_key) or start)
    except ScriptError as e:
        problem = {"line": e.line, "message": str(e)}
    code = monaco_editor(start, {n: list(df.columns) for n, df in data.items()},
                         problem=problem, key=editor_key)
    if problem:
        st.caption(f"⚠️ {problem['message']}")
    unit = st.text_input("Unit (optional)", value=current["unit"] if current else "", max_chars=10,
                         placeholder="€, %, days", key=f"unit_{draft}").strip()

    if st.button("Test formula", type="primary"):
        try:
            state["test"] = {"result": run_formula(code, load_tables(tables))}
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
        result = run_formula(code, load_tables(tables))
    except ScriptError as e:
        st.error(f"Not saved, because the formula doesn't work yet. {e}")
        return
    kind = "table" if isinstance(result, TableResult) else "number"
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
**Already in place:** each formula runs in its own process with a time and memory limit, no
passwords, and only the tables you picked. RestrictedPython limits what the code can do.

**Use sample data only for now.** Before real data, add:

- **A container per run with no network**: today a hook inside Python blocks the network. A container
  blocks it from outside, which is much harder to get around.
- **Login with an admin role**: names are only typed in today, so they prove nothing.
- **PostgreSQL**: today everything resets when the app restarts.
- **An audit log**: who wrote, changed and ran what, on which tables, and when. Append-only.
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
