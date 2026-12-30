"""Settings, access files and migrations fail safely."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from kpi_studio.access import load_access
from kpi_studio.config import ROOT, load_settings
from kpi_studio.errors import StudioError
from kpi_studio.models import metadata

GOOD = {"KPI_MODE": "production", "ACCESS_FILE": "access.toml", "RUNNER_URL": "http://runner:8600",
        "RUNNER_TOKEN": "t" * 32, "APP_DATABASE_URL": "postgresql+psycopg://a@h/d",
        "DATA_DATABASE_URL": "postgresql+psycopg://b@h/d"}


def test_production_needs_every_setting():
    assert not load_settings(GOOD).demo
    for name in GOOD:
        if name != "KPI_MODE":
            with pytest.raises(StudioError):
                load_settings({k: v for k, v in GOOD.items() if k != name})
    for change in ({"RUNNER_TOKEN": "short"}, {"APP_DATABASE_URL": "sqlite://"}, {"KPI_MODE": "prod"},
                   {"DATA_DATABASE_URL": GOOD["APP_DATABASE_URL"]}):
        with pytest.raises(StudioError):
            load_settings({**GOOD, **change})


def test_demo_refuses_to_run_next_to_a_real_database():
    assert load_settings({}).demo
    with pytest.raises(StudioError):
        load_settings({"APP_DATABASE_URL": GOOD["APP_DATABASE_URL"]})


def test_secrets_can_come_from_files(tmp_path):
    (tmp_path / "token").write_text("s" * 40 + "\n")
    env = {k: v for k, v in GOOD.items() if k != "RUNNER_TOKEN"} | {"RUNNER_TOKEN_FILE": str(tmp_path / "token")}
    assert load_settings(env).runner_token == "s" * 40


@pytest.mark.parametrize("text", [
    '[users."a@b.c"]\nrole = "admin"',
    '[users."a@b.c"]\nrole = "viewer"\ntables = ["unknown"]',
    '[tables.sales]\ncolumns = []',
    '[tables.sales]\ncolumns = ["a"]\ndate_column = "b"',
])
def test_mistakes_in_the_access_file_stop_the_app(tmp_path, text):
    (tmp_path / "access.toml").write_text(text)
    with pytest.raises(StudioError):
        load_access(tmp_path / "access.toml")


def test_migrations_match_the_models(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path}/m.db"
    monkeypatch.setenv("MIGRATION_DATABASE_URL", url)
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")
    with create_engine(url).connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), metadata) == []
