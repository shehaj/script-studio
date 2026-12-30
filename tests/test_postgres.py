"""The real setup on PostgreSQL: deploy/database.sql, migrations, and the three users.

Skipped unless TEST_POSTGRES names a throwaway server, for example:
    TEST_POSTGRES=postgresql+psycopg://postgres:pw@localhost:5432 pytest tests/test_postgres.py
It creates (and first deletes) the databases kpi_studio and company_data on that server.
"""

import os
import re

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import ProgrammingError

from kpi_studio.config import ROOT
from kpi_studio.demo import sample_tables
from kpi_studio.errors import StudioError
from kpi_studio.service import Studio, now

SERVER = os.environ.get("TEST_POSTGRES")
pytestmark = pytest.mark.skipif(not SERVER, reason="TEST_POSTGRES is not set")
COUNT = "def transform(df):\n    return len(df)\n"


def url(user, database):
    return make_url(SERVER).set(username=user, password="test", database=database).render_as_string(False)


def run_admin(database, *statements):
    engine = create_engine(make_url(SERVER).set(database=database), isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)
    engine.dispose()


@pytest.fixture(scope="module")
def pg(access):
    run_admin("postgres", "DROP DATABASE IF EXISTS kpi_studio WITH (FORCE)",
              "DROP DATABASE IF EXISTS company_data WITH (FORCE)",
              *(f"DROP ROLE IF EXISTS {r}" for r in ("kpi_owner", "kpi_app", "kpi_reader")))
    script = re.sub(r"--.*", "", (ROOT / "deploy" / "database.sql").read_text())
    script = re.sub(r"CHANGE_ME_\d", "test", script)
    before, after = script.split("\\connect kpi_studio")
    run_admin("postgres", *(s for s in before.split(";") if s.strip()), "CREATE DATABASE company_data")
    run_admin("kpi_studio", *(s for s in after.split(";") if s.strip()))

    admin = create_engine(make_url(SERVER).set(database="company_data"))
    for name, df in sample_tables(now()).items():
        df.to_sql(name, admin, index=False)
    with admin.begin() as connection:
        connection.execute(text("ALTER TABLE sales ALTER order_date TYPE date USING order_date::date, "
                                "ALTER unit_price TYPE numeric(12, 2)"))
        connection.execute(text("GRANT SELECT ON sales, customers, salaries TO kpi_reader"))
    admin.dispose()

    os.environ["MIGRATION_DATABASE_URL"] = url("kpi_owner", "kpi_studio")
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")
    return Studio(create_engine(url("kpi_app", "kpi_studio")), create_engine(url("kpi_reader", "company_data")), access)


def test_the_whole_flow(pg, people):
    ana, marco = people["ana"], people["marco"]
    revenue = ("def transform(df):\n    df['order_date'] = pd.to_datetime(df['order_date'])\n"
               "    recent = df[df['order_date'] > df['order_date'].max() - pd.Timedelta(days=30)]\n"
               "    return (recent['quantity'] * recent['unit_price']).sum()\n")
    assert pg.save(ana, "Revenue", 0, "€", ["sales"], revenue, "First") == 1
    pg.decide(marco, "Revenue", 1, "approved")
    value = pg.record(ana, "Revenue")
    stored = pg.values(ana, "Revenue")[-1]
    assert value > 0 and stored["value"] == value and stored["data_used"]["sales"]["rows"] == 400
    assert pg.save(ana, "Revenue", 1, "€", ["sales"], COUNT, "Count") == 2
    assert pg.restore(ana, "Revenue", 1) == 3
    with pytest.raises(StudioError):
        pg.save(ana, "Revenue", 1, "€", ["sales"], COUNT + "# x", "Late")
    assert pg.audit(marco)[0]["action"] == "restore"


@pytest.mark.parametrize("table", ["formula_versions", "decisions", "kpi_values", "audit_log"])
@pytest.mark.parametrize("statement", ["UPDATE {} SET id = 0", "DELETE FROM {}", "TRUNCATE {}", "DROP TABLE {}"])
def test_the_app_user_cannot_change_history(pg, table, statement):
    with pytest.raises(ProgrammingError), pg.engine.begin() as connection:
        connection.execute(text(statement.format(table)))


def test_the_reader_only_reads(pg):
    for statement in ("DELETE FROM sales", "INSERT INTO customers (name) VALUES ('x')", "CREATE TABLE x (a int)"):
        with pytest.raises(ProgrammingError), pg.data_engine.begin() as connection:
            connection.execute(text(statement))
    with pytest.raises(Exception, match="permission denied"):
        create_engine(url("kpi_reader", "kpi_studio")).connect()
