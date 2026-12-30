"""The app's own tables. Rows are only ever added, never changed or deleted.

In PostgreSQL the app's user gets only SELECT and INSERT on them (see deploy/database.sql).
"""

from sqlalchemy import (JSON, CheckConstraint, Column, DateTime, Float, ForeignKeyConstraint, Index,
                        Integer, MetaData, String, Table, Text, UniqueConstraint)

metadata = MetaData(naming_convention={
    "ix": "ix_%(column_0_label)s", "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s", "fk": "fk_%(table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s"})


def when(name):
    return Column(name, DateTime(timezone=True), nullable=False)


formula_versions = Table(
    "formula_versions", metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(60), nullable=False),
    Column("version", Integer, nullable=False),
    Column("kind", String(10), nullable=False),
    Column("unit", String(10), nullable=False),
    Column("tables", JSON, nullable=False),
    Column("code", Text, nullable=False),
    Column("note", String(200), nullable=False),
    Column("author", String(254), nullable=False),
    when("created_at"),
    UniqueConstraint("name", "version"),
    CheckConstraint("kind IN ('number', 'table')", name="kind"),
)

decisions = Table(
    "decisions", metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(60), nullable=False),
    Column("version", Integer, nullable=False),
    Column("decision", String(10), nullable=False),
    Column("note", String(200), nullable=False),
    Column("decided_by", String(254), nullable=False),
    when("decided_at"),
    UniqueConstraint("name", "version"),
    ForeignKeyConstraint(["name", "version"], ["formula_versions.name", "formula_versions.version"]),
    CheckConstraint("decision IN ('approved', 'rejected')", name="decision"),
)

kpi_values = Table(
    "kpi_values", metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(60), nullable=False),
    Column("version", Integer, nullable=False),
    Column("value", Float, nullable=False),
    Column("data_used", JSON, nullable=False),
    Column("recorded_by", String(254), nullable=False),
    when("recorded_at"),
    ForeignKeyConstraint(["name", "version"], ["formula_versions.name", "formula_versions.version"]),
    Index(None, "name", "recorded_at"),
)

audit_log = Table(
    "audit_log", metadata,
    Column("id", Integer, primary_key=True),
    when("at"),
    Column("user", String(254), nullable=False),
    Column("action", String(30), nullable=False),
    Column("target", String(100), nullable=False),
    Column("details", JSON, nullable=False),
    Index(None, "at"),
)
