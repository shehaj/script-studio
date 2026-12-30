"""Rights, approvals and history. The same rules must hold on PostgreSQL (test_postgres.py)."""

import pytest
from sqlalchemy import select, text

from kpi_studio.errors import Denied, StudioError
from kpi_studio.models import audit_log
from kpi_studio.sandbox import ScriptError

REVENUE, REFUND, SALARY = "Revenue, last 30 days", "Refund rate", "Average monthly salary"
COUNT = "def transform(df):\n    return len(df)\n"


def test_people_only_see_formulas_whose_tables_they_can_use(studio, people):
    assert SALARY in [f["name"] for f in studio.formulas(people["elena"])]
    for who in ("ana", "luca"):
        assert SALARY not in [f["name"] for f in studio.formulas(people[who])]
        for action in (studio.formula, studio.values, studio.record, studio.run_report):
            with pytest.raises(Denied):
                action(people[who], SALARY)
        with pytest.raises(Denied):
            studio.preview(people[who], "salaries")
    with pytest.raises(Denied):
        studio.test(people["ana"], COUNT, ["salaries"])
    with pytest.raises(Denied):
        studio.save(people["ana"], "Sneaky", 0, "", ["sales", "salaries"], COUNT, "x")
    with pytest.raises(Denied):
        studio.test(people["ana"], COUNT, ["formula_versions"])


def test_viewers_can_only_look(studio, people):
    luca = people["luca"]
    assert studio.values(luca, REVENUE)
    for action in (lambda: studio.test(luca, COUNT, ["sales"]), lambda: studio.record(luca, REVENUE),
                   lambda: studio.save(luca, "New", 0, "", ["sales"], COUNT, "x"),
                   lambda: studio.restore(luca, REVENUE, 1), lambda: studio.audit(luca),
                   lambda: studio.decide(luca, REFUND, 2, "approved"), lambda: studio.compare(luca, REFUND, 2)):
        with pytest.raises(Denied):
            action()


def test_hidden_columns_are_never_loaded(studio, people):
    with studio.data_engine.connect() as connection:
        assert "email" in connection.execute(text("SELECT * FROM customers")).keys()
    assert list(studio.preview(people["marco"], "customers").columns) == ["customer_id", "name", "region", "segment"]
    with pytest.raises(ScriptError, match="email"):
        studio.test(people["marco"], "def transform(df):\n    return df['email'].nunique()", ["customers"])


def test_a_change_is_only_used_after_someone_else_approves(studio, people):
    elena, marco = people["elena"], people["marco"]
    assert studio.save(elena, REVENUE, 2, "€", ["sales"], COUNT, "Count") == 3
    assert studio.formula(elena, REVENUE)["official"]["version"] == 2
    studio.record(elena, REVENUE)
    assert studio.values(elena, REVENUE)[-1]["version"] == 2
    with pytest.raises(Denied):
        studio.decide(elena, REVENUE, 3, "approved")
    assert studio.compare(marco, REVENUE, 3)[1] == 400.0
    studio.decide(marco, REVENUE, 3, "approved")
    assert studio.record(elena, REVENUE) == 400.0
    with pytest.raises(StudioError):
        studio.decide(marco, REVENUE, 3, "rejected", "too late")


def test_approvers_cannot_approve_their_own_work(studio, people):
    marco = people["marco"]
    studio.save(marco, "Orders", 0, "", ["sales"], COUNT, "First")
    with pytest.raises(Denied, match="your own"):
        studio.decide(marco, "Orders", 1, "approved")
    with pytest.raises(StudioError, match="no approved"):
        studio.record(marco, "Orders")


def test_rejecting_needs_a_reason_and_keeps_the_old_formula(studio, people):
    with pytest.raises(StudioError, match="reason"):
        studio.decide(people["marco"], REFUND, 2, "rejected")
    studio.decide(people["marco"], REFUND, 2, "rejected", "Not agreed")
    formula = studio.formula(people["marco"], REFUND)
    assert formula["official"]["version"] == 1 and formula["pending"] == []


def test_an_older_pending_version_cannot_replace_a_newer_official_one(studio, people):
    ana, marco = people["ana"], people["marco"]
    studio.save(ana, REFUND, 2, "%", ["sales"], COUNT, "Newer")
    studio.decide(marco, REFUND, 3, "approved")
    with pytest.raises(StudioError, match="no longer pending"):
        studio.decide(marco, REFUND, 2, "approved")


def test_restore_makes_a_new_version_that_needs_approval(studio, people):
    assert studio.restore(people["ana"], REVENUE, 1) == 3
    formula = studio.formula(people["ana"], REVENUE)
    assert formula["latest"]["code"] == formula["versions"][-1]["code"]
    assert formula["official"]["version"] == 2 and len(formula["versions"]) == 3


def test_saving_mistakes_are_refused(studio, people):
    ana = people["ana"]
    current = studio.formula(ana, REVENUE)["latest"]
    for args, message in [
        ((REVENUE, 1, "€", ["sales"], COUNT, "x"), "newer version"),
        ((REVENUE, 2, "€", ["sales"], current["code"], "x"), "Nothing changed"),
        ((REVENUE, 2, "€", ["sales"], "def transform(df):\n    return df", "x"), "used to return a number"),
        (("refund RATE", 0, "", ["sales"], COUNT, "x"), "not available"),
        ((SALARY, 0, "", ["sales"], COUNT, "x"), "not available"),
        (("New", 0, "", ["sales"], COUNT, " "), "Fill in"),
    ]:
        with pytest.raises(StudioError, match=message):
            studio.save(ana, *args)
    with pytest.raises(ScriptError):
        studio.save(ana, "Broken", 0, "", ["sales"], "def transform(df):\n    return df['nope']", "x")


def test_values_say_which_data_they_used(studio, people):
    ana = people["ana"]
    studio.record(ana, REVENUE)
    studio.record(ana, REVENUE)
    first, second = studio.values(ana, REVENUE)[-2:]
    assert first["data_used"]["sales"]["rows"] == 400 and "newest" in first["data_used"]["sales"]
    assert first["data_used"] == second["data_used"]
    with studio.engine.begin() as connection:
        connection.execute(text("UPDATE sales SET quantity = quantity + 1 WHERE order_id = 400"))
    studio.record(ana, REVENUE)
    assert studio.values(ana, REVENUE)[-1]["data_used"] != second["data_used"]


def test_every_action_is_in_the_audit_log_without_data(studio, people):
    secret = "def transform(df):\n    return int(df['name'].iloc[0])"  # the error text contains a name
    with pytest.raises(ScriptError, match="Acme"):
        studio.test(people["ana"], secret, ["customers"])
    with pytest.raises(Denied):
        studio.values(people["luca"], SALARY)
    studio.record(people["ana"], REVENUE)
    log = studio.audit(people["marco"])
    assert [(x["user"].split("@")[0], x["action"]) for x in log[:4]] == [
        ("ana", "record"), ("ana", "calculate"), ("luca", "denied"), ("ana", "test")]
    assert "Acme" not in str(log)


def test_the_data_connection_is_read_only(studio):
    with pytest.raises(Exception, match="readonly"), studio.data_engine.begin() as connection:
        connection.execute(text("DELETE FROM sales"))
    with studio.engine.connect() as connection:
        assert connection.execute(select(audit_log)).first()
