"""Made-up data and history for the demo. Nothing here is used in production."""

import tempfile
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, insert

from kpi_studio.data import describe, read_table
from kpi_studio.models import audit_log, decisions, formula_versions, kpi_values, metadata
from kpi_studio.sandbox import ScriptError, run_jobs
from kpi_studio.service import Studio, now

ANA, ELENA, MARCO = "ana@example.com", "elena@example.com", "marco@example.com"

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

REFUND_V1 = '''def transform(df):
    refunded = (df["status"] == "refunded").sum()
    return refunded / len(df) * 100
'''

REFUND_V2 = '''def transform(df):
    df["total"] = df["quantity"] * df["unit_price"]
    refunded = df[df["status"] == "refunded"]["total"].sum()
    return refunded / df["total"].sum() * 100
'''

ENTERPRISE_SHARE = '''def transform(tables):
    df = tables["sales"].merge(tables["customers"], on="customer_id")
    df["total"] = df["quantity"] * df["unit_price"]
    enterprise = df[df["segment"] == "Enterprise"]["total"].sum()
    return enterprise / df["total"].sum() * 100
'''

AVERAGE_SALARY = '''def transform(df):
    return df["monthly_salary"].mean()
'''

REVENUE_BY_CUSTOMER = '''def transform(tables):
    df = tables["sales"].merge(tables["customers"], on="customer_id")
    df["revenue"] = df["quantity"] * df["unit_price"]
    result = df.groupby(["name", "segment"], as_index=False)["revenue"].sum()
    return result.sort_values("revenue", ascending=False)
'''

# name, kind, unit, tables, [(weeks ago, author, note, approved, code), ...]
FORMULAS = [
    ("Revenue, last 30 days", "number", "€", ["sales"], [
        (13, ANA, "First version", True, REVENUE_V1),
        (5, ELENA, "Leave out refunded orders", True, REVENUE_V2)]),
    ("Refund rate", "number", "%", ["sales"], [
        (13, ANA, "First version", True, REFUND_V1),
        (0, ANA, "Count refunded money instead of refunded orders", False, REFUND_V2)]),
    ("Enterprise share of revenue", "number", "%", ["customers", "sales"], [
        (13, ELENA, "First version", True, ENTERPRISE_SHARE)]),
    ("Average monthly salary", "number", "€", ["salaries"], [
        (13, ELENA, "First version", True, AVERAGE_SALARY)]),
    ("Revenue by customer", "table", "", ["customers", "sales"], [
        (10, ANA, "First version", True, REVENUE_BY_CUSTOMER)]),
]


def sample_tables(today):
    rng = np.random.default_rng(7)
    names = ["Acme", "Globex", "Initech", "Umbra", "Hooli", "Vandelay", "Stark", "Wonka"]
    customers = pd.DataFrame({
        "customer_id": range(1, 9),
        "name": names,
        "region": ["North", "South", "East", "West", "North", "South", "East", "West"],
        "segment": ["Enterprise", "SMB", "SMB", "Startup", "Enterprise", "SMB", "Startup", "SMB"],
        "email": [f"contact@{n.lower()}.example" for n in names],
        "phone": [f"555-01{i:02}" for i in range(8)],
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
    salaries = pd.DataFrame({
        "employee_id": range(1, 25),
        "employee_name": [f"Employee {i}" for i in range(1, 25)],
        "department": rng.choice(["Sales", "Support", "IT", "Finance"], 24),
        "monthly_salary": rng.integers(18, 52, 24) * 100.0,
    })
    return {"sales": sales, "customers": customers, "salaries": salaries}


def demo_studio(access):
    """A Studio on a new temporary SQLite file, filled with sample data and history."""
    path = Path(tempfile.mkdtemp(prefix="kpi-studio-")) / "demo.db"
    engine = create_engine(f"sqlite:///{path}")
    read_only = create_engine(f"sqlite:///file:{path}?mode=ro&uri=true")
    metadata.create_all(engine)
    today = now()
    for name, df in sample_tables(today).items():
        df.to_sql(name, engine, index=False)

    # Each week's value is really calculated, with the formula in use that week and only the
    # orders that existed by then.
    data = {t: read_table(read_only, access.tables[t]) for t in access.tables}
    jobs, rows = [], []
    with engine.begin() as connection:
        for name, kind, unit, tables, versions in FORMULAS:
            for number, (weeks, author, note, approved, code) in enumerate(versions, start=1):
                created = today - timedelta(weeks=weeks, hours=3)
                connection.execute(insert(formula_versions).values(
                    name=name, version=number, kind=kind, unit=unit, tables=tables, code=code,
                    note=note, author=author, created_at=created))
                connection.execute(insert(audit_log).values(
                    at=created, user=author, action="save", target=name, details={"version": number}))
                if approved:
                    connection.execute(insert(decisions).values(
                        name=name, version=number, decision="approved", note="", decided_by=MARCO,
                        decided_at=created + timedelta(hours=1)))
                    connection.execute(insert(audit_log).values(
                        at=created + timedelta(hours=1), user=MARCO, action="approved", target=name,
                        details={"version": number}))
            if kind == "table":
                continue
            for week in range(12, -1, -1):
                day = today - timedelta(weeks=week)
                number, code = [(i, v[4]) for i, v in enumerate(versions, start=1) if v[3] and v[0] >= week][-1]
                known = {t: data[t] for t in tables}
                if "sales" in known:
                    sales = known["sales"]
                    known["sales"] = sales[sales["order_date"] <= day.strftime("%Y-%m-%d")].reset_index(drop=True)
                jobs.append((code, known))
                rows.append({"name": name, "version": number, "recorded_by": ELENA, "recorded_at": day,
                             "data_used": {t: describe(access.tables[t], df) for t, df in known.items()}})
        for row, value in zip(rows, run_jobs(jobs, time_limit=60)):
            if isinstance(value, ScriptError):
                raise value
            connection.execute(insert(kpi_values).values(value=value, **row))
    return Studio(engine, read_only, access)
