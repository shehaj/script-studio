"""The screens. They only show things: every right is checked in service.py."""

import difflib

import altair as alt
import pandas as pd
import streamlit as st

from kpi_studio.errors import StudioError
from kpi_studio.sandbox import PREVIEW_ROWS, ScriptError, TableResult, check_script
from monaco_editor import monaco_editor

PROBLEMS = (StudioError, ScriptError)
CHART_COLOR = "#257de0"  # readable on light and dark backgrounds
NEW = "➕ New formula"
STATUS = {"official": "✅ official", "pending": "⏳ waiting for approval", "approved": "approved earlier",
          "rejected": "❌ rejected", "replaced": "never approved, replaced"}

STARTER = '''def transform(df):
    # One table: use df. Several tables: rename df to tables, then use tables["sales"].
    # Return a number for a KPI, or a DataFrame for a table. pd and np are available.
    return len(df)
'''

ABOUT = """
**How it works:** editors write formulas, an approver checks them, and only approved formulas
produce official KPI values. Every version, value and action is kept. Nothing is overwritten.

**How formulas are kept safe:** each one runs in its own process with a time and memory limit, no
passwords, and only the tables its user may see. In production that process is in a separate
container with no internet and no database access.
"""


def show(settings, studio, user):
    if settings.demo:
        st.caption("Demo with made-up data, shared by all visitors. It resets when the app restarts. "
                   "Switch the demo user to see what each role can do.")
    if "flash" in st.session_state:
        st.toast(st.session_state.pop("flash"), icon="✅")

    pages = {"KPIs": kpi_page}
    if user.has_role("editor"):
        pages["Edit formulas"] = edit_page
    pages["History"] = history_page
    if user.has_role("approver"):
        pages["Approvals"] = approvals_page
        pages["Audit log"] = audit_page
    pages["About"] = lambda studio, user: st.markdown(ABOUT)
    for tab, page in zip(st.tabs(list(pages), key=f"tabs_{user.role}"), pages.values()):
        with tab:
            try:
                page(studio, user)
            except PROBLEMS as e:
                st.error(str(e))


# ------------------------------------------------------------------ helpers ---

def fmt(value, unit=""):
    text = f"{value:,.0f}" if abs(value) >= 1000 else f"{value:,.2f}"
    return f"{text} {unit}".strip()


def stamp(when):
    return when.strftime("%Y-%m-%d %H:%M")


def person(studio, email):
    user = studio.access.find_user(email)
    return user.name if user else email


def done(message):
    """Show a message after the page has reloaded with the new state."""
    st.session_state["flash"] = message
    st.rerun()


def show_table(table):
    st.dataframe(table.preview, hide_index=True)
    if table.rows > PREVIEW_ROWS:
        st.caption(f"Showing the first {PREVIEW_ROWS} of {table.rows} rows.")


def show_diff(old, new):
    lines = list(difflib.unified_diff(old["code"].splitlines(), new["code"].splitlines(), n=100, lineterm=""))[3:]
    st.markdown(f"**Changes since v{old['version']}**")
    st.code("\n".join(lines) or "The code is the same.", language="diff")


def show_comparison(old, new, unit, old_label, new_label):
    before, after = st.columns(2)
    before.metric(old_label, fmt(old, unit))
    change = f"{(new - old) / abs(old):+.1%}" if old else None
    after.metric(new_label, fmt(new, unit), delta=change, delta_color="off")


# --------------------------------------------------------------------- KPIs ---

def kpi_chart(values, unit):
    """Value over time, with a marker where the formula version changed."""
    df = pd.DataFrame(values)
    df["formula"] = "v" + df["version"].astype(str)
    df["shown"] = [fmt(v, unit) for v in df["value"]]
    changes = df[df["version"] != df["version"].shift()].iloc[1:]
    df, changes = (d[["recorded_at", "value", "formula", "shown"]] for d in (df, changes))
    x = alt.X("recorded_at:T", title=None, axis=alt.Axis(grid=False, format="%d %b", tickCount=5))
    y = alt.Y("value:Q", title=unit, scale=alt.Scale(zero=False, padding=12), axis=alt.Axis(tickCount=4))
    tooltip = [alt.Tooltip("recorded_at:T", title="Date", format="%d %b %Y"),
               alt.Tooltip("shown:N", title="Value"), alt.Tooltip("formula:N", title="Formula")]
    line = alt.Chart(df).mark_line(color=CHART_COLOR, strokeWidth=2).encode(x=x, y=y)
    points = alt.Chart(df).mark_circle(color=CHART_COLOR, size=64, opacity=1).encode(x=x, y=y, tooltip=tooltip)
    hover = alt.Chart(df).mark_circle(size=500, opacity=0).encode(x=x, y=y, tooltip=tooltip)
    rule = alt.Chart(changes).mark_rule(color="#898781", strokeDash=[4, 4]).encode(x=x)
    label = alt.Chart(changes).mark_text(color="#898781", align="left", dx=5, baseline="top").encode(
        x=x, y=alt.value(0), text="label:N").transform_calculate(label="'formula ' + datum.formula")
    st.altair_chart((rule + line + points + label + hover).properties(height=190))


def kpi_card(studio, user, formula):
    name, official = formula["name"], formula["official"]
    values = studio.values(user, name)
    unit = official["unit"] if official else formula["latest"]["unit"]
    with st.container(border=True):
        left, right = st.columns([1, 2])
        with left:
            if values:
                last = values[-1]
                st.metric(name, fmt(last["value"], unit))
                st.caption(f"Formula v{last['version']} · {stamp(last['recorded_at'])} UTC · "
                           f"{person(studio, last['recorded_by'])}")
                if official and last["version"] != official["version"]:
                    st.warning(f"The official formula is now v{official['version']}. Record a new value to use it.")
            else:
                st.metric(name, "–")
                st.caption("No value recorded yet." if official else "Waiting for a first approval.")
            if formula["pending"]:
                st.caption(f"⏳ v{formula['pending'][0]['version']} is waiting for approval.")
            if official and user.has_role("editor") and st.button("Record value now", key=f"record_{name}"):
                try:
                    value = studio.record(user, name)
                except PROBLEMS as e:
                    st.error(str(e))
                else:
                    done(f"Recorded {name}: {fmt(value, unit)} with formula v{official['version']}.")
        with right:
            if len(values) > 1:
                kpi_chart(values, unit)
            else:
                st.caption("The chart appears after two recorded values.")


def kpi_page(studio, user):
    formulas = studio.formulas(user)
    if not formulas:
        st.info("There are no KPIs you have access to yet.")
    for formula in formulas:
        if formula["latest"]["kind"] == "number":
            kpi_card(studio, user, formula)

    reports = [f for f in formulas if f["latest"]["kind"] == "table"]
    if reports:
        st.subheader("Table reports")
        st.caption("These formulas return a table. Results are only shown, not stored.")
    for formula in reports:
        official = formula["official"]
        with st.container(border=True):
            st.markdown(f"**{formula['name']}** · " + (f"v{official['version']}" if official else "waiting for approval"))
            if not official:
                continue
            key = f"report_{formula['name']}"
            if st.button("Run", key=f"button_{key}"):
                try:
                    result = studio.run_report(user, formula["name"])
                except PROBLEMS as e:
                    result = str(e)
                st.session_state[key] = (official["version"], result)
            version, result = st.session_state.get(key, (None, None))
            if version == official["version"]:
                if isinstance(result, str):
                    st.error(result)
                else:
                    show_table(result)


# --------------------------------------------------------------------- edit ---

def show_test(studio, user, outcome, current, unit):
    if "error" in outcome:
        st.error(outcome["error"])
        return
    result = outcome["result"]
    if isinstance(result, TableResult):
        st.success(f"It worked: {result.rows} rows, {result.columns} columns. Nothing was saved.")
        show_table(result)
        return
    st.success("It worked. Nothing was saved.")
    if isinstance(outcome.get("before"), float):
        show_comparison(outcome["before"], result, unit,
                        f"Saved formula (v{current['version']})", "Your formula, same data")
    else:
        st.metric("Result", fmt(result, unit))


def edit_page(studio, user):
    state = st.session_state
    if "open_next" in state:  # set after a save, before the dropdown is drawn
        state["choice"] = state.pop("open_next")
    formulas = {f["name"]: f for f in studio.formulas(user)}
    choice = st.selectbox("Formula", [NEW, *formulas], key="choice")

    # Keep the version that was opened, so someone else's save can't replace a draft.
    if state.get("opened", (None,))[0] != choice:
        state["opened"] = (choice, None if choice == NEW else formulas[choice]["latest"])
        state["draft_id"] = state.get("draft_id", 0) + 1
        state.pop("test", None)
    current, draft = state["opened"][1], state["draft_id"]
    if current and formulas[choice]["latest"]["version"] != current["version"]:
        st.warning(f"Someone saved a newer version while you had v{current['version']} open.")
        if st.button("Load the newest version (discards your changes)"):
            state.pop("opened")
            st.rerun()

    allowed = [t for t in studio.access.tables if t in user.tables]
    tables = st.multiselect("Tables the formula can use", allowed,
                            default=current["tables"] if current else allowed[:1], key=f"tables_{draft}")
    if not tables:
        st.info("Pick at least one table.")
        return
    columns = {}
    for name, place in zip(tables, st.columns(len(tables))):
        with place:
            df = studio.preview(user, name)
            columns[name] = list(df.columns)
            st.caption(f"**{name}**: " + ", ".join(f"`{c}`" for c in df.columns))
            st.dataframe(df, hide_index=True)

    # The editor's latest code is already in session state, so problems show while typing.
    editor_key = f"editor_{draft}"
    start = current["code"] if current else STARTER
    problem = None
    try:
        check_script(state.get(editor_key) or start)
    except ScriptError as e:
        problem = {"line": e.line, "message": str(e)}
    code = monaco_editor(start, columns, problem=problem, key=editor_key)
    if problem:
        st.caption(f"⚠️ {problem['message']}")
    unit = st.text_input("Unit (optional)", value=current["unit"] if current else "", max_chars=10,
                         placeholder="€, %, days", key=f"unit_{draft}").strip()

    if st.button("Test formula", type="primary"):
        try:
            outcome = {"result": studio.test(user, code, tables, current["name"] if current else "")}
        except PROBLEMS as e:
            outcome = {"error": str(e)}
        if current and isinstance(outcome.get("result"), float):
            try:
                outcome["before"] = studio.test(user, current["code"], current["tables"], current["name"])
            except PROBLEMS:
                pass  # the saved formula fails, so there is nothing to compare with
        state["test"] = {**outcome, "input": (code, tables)}
    if "test" in state:
        if state["test"]["input"] == (code, tables):
            show_test(studio, user, state["test"], current, unit)
        else:
            st.caption("The formula or tables changed since the last test. Test again to see the result.")

    with st.form(f"save_{draft}"):
        name = current["name"] if current else st.text_input("Formula name", max_chars=60,
                                                             placeholder="Average order value")
        note = st.text_input("What changed and why?", max_chars=200, placeholder="Leave out refunded orders")
        submitted = st.form_submit_button(f"Save as v{current['version'] + 1}" if current else "Save formula")
    if submitted:
        if name.strip() == NEW:
            raise StudioError("Use another name.")
        version = studio.save(user, name, current["version"] if current else 0, unit, tables, code, note)
        state.pop("opened")
        state["open_next"] = name.strip()
        done(f"Saved {name.strip()} v{version}. It is used once an approver accepts it.")


# ------------------------------------------------------------------ history ---

def history_page(studio, user):
    formulas = {f["name"]: f for f in studio.formulas(user)}
    if not formulas:
        st.info("There is no history you have access to yet.")
        return
    name = st.selectbox("Show history for", list(formulas))
    versions = formulas[name]["versions"]

    st.subheader("Formula versions")
    for i, v in enumerate(versions):
        title = (f"v{v['version']} · {STATUS[v['status']]} · {stamp(v['created_at'])} UTC · "
                 f"{person(studio, v['author'])} · {v['note']}")
        with st.expander(title, expanded=i == 0):
            st.caption("Tables: " + ", ".join(v["tables"]) + (f" · Unit: {v['unit']}" if v["unit"] else ""))
            if v["decision"]:
                st.caption(f"{v['decision'].capitalize()} by {person(studio, v['decided_by'])}"
                           + (f": {v['decision_note']}" if v["decision_note"] else ""))
            if i + 1 < len(versions):
                show_diff(versions[i + 1], v)
            st.markdown("**Full formula**")
            st.code(v["code"], language="python")
            if i > 0 and user.has_role("editor") and st.button(
                    f"Restore v{v['version']}", key=f"restore_{name}_{v['version']}"):
                new = studio.restore(user, name, v["version"])
                if st.session_state.get("opened", (None,))[0] == name:
                    st.session_state.pop("opened")
                done(f"Restored v{v['version']} as v{new}. It is used once an approver accepts it.")

    values = studio.values(user, name)[::-1]
    if values:
        st.subheader("Recorded values")
        unit = versions[0]["unit"]
        st.dataframe(pd.DataFrame([{
            "Date (UTC)": stamp(x["recorded_at"]), "Value": fmt(x["value"], unit), "Formula": f"v{x['version']}",
            "Recorded by": person(studio, x["recorded_by"]),
            "Data used": "; ".join(f"{t}: {d['rows']} rows" + (f" up to {d['newest']}" if "newest" in d else "")
                                   for t, d in x["data_used"].items()),
            "Data fingerprint": ", ".join(d["fingerprint"] for d in x["data_used"].values()),
        } for x in values]), hide_index=True)
        st.caption("Same fingerprint means exactly the same data. So if a value changed and the fingerprint "
                   "didn't, the formula is the reason.")


# ---------------------------------------------------------------- approvals ---

def approvals_page(studio, user):
    waiting = [(f, v) for f in studio.formulas(user) for v in f["pending"]]
    if not waiting:
        st.info("Nothing is waiting for approval.")
    for formula, v in waiting:
        name, version, official = formula["name"], v["version"], formula["official"]
        key = f"{name}_{version}"
        with st.container(border=True):
            st.markdown(f"**{name}** · v{version} by {person(studio, v['author'])}")
            st.write(v["note"])
            if official:
                show_diff(official, v)
            else:
                st.code(v["code"], language="python")
            if st.button("Compare results", key=f"compare_{key}"):
                try:
                    st.session_state[f"compared_{key}"] = studio.compare(user, name, version)
                except PROBLEMS as e:
                    st.error(str(e))
            if f"compared_{key}" in st.session_state:
                old, new = st.session_state[f"compared_{key}"]
                if isinstance(new, TableResult):
                    show_table(new)
                elif isinstance(old, float):
                    show_comparison(old, new, v["unit"], f"Official (v{official['version']})", f"New (v{version})")
                else:
                    st.metric("Result", fmt(new, v["unit"]))
            if v["author"] == user.email:
                st.caption("Someone else has to approve this, because you wrote it.")
                continue
            note = st.text_input("Comment (needed to reject)", max_chars=200, key=f"note_{key}")
            yes, no, _ = st.columns([1, 1, 4])
            for place, label, decision in ((yes, "Approve", "approved"), (no, "Reject", "rejected")):
                if place.button(label, key=f"{decision}_{key}", type="primary" if decision == "approved" else "secondary"):
                    try:
                        studio.decide(user, name, version, decision, note)
                    except PROBLEMS as e:
                        st.error(str(e))
                    else:
                        done(f"{name} v{version} was {decision}."
                             + (" Record a value on the KPIs tab to use it." if decision == "approved" else ""))


def audit_page(studio, user):
    st.caption("The newest 500 actions. The app can add lines here, but not change or delete them.")
    st.dataframe(pd.DataFrame([{
        "Time (UTC)": stamp(x["at"]), "User": x["user"], "Action": x["action"], "Target": x["target"],
        "Details": ", ".join(f"{k}: {', '.join(v) if isinstance(v, list) else str(v)[:12]}"
                             for k, v in x["details"].items()),
    } for x in studio.audit(user)]), hide_index=True)
