"""Who may do what, and which tables and columns exist for the app.

Read from a TOML file, so every change to access can be reviewed. See access.demo.toml.
"""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from kpi_studio.errors import StudioError

ROLES = ("viewer", "editor", "approver")  # each role can also do what the earlier ones can


@dataclass(frozen=True)
class User:
    email: str
    name: str
    role: str
    tables: frozenset

    def has_role(self, role):
        return ROLES.index(self.role) >= ROLES.index(role)

    def can_use(self, tables):
        return set(tables) <= self.tables


@dataclass(frozen=True)
class DataTable:
    name: str
    columns: tuple          # only these are ever read from the database
    source: str             # real table name, optionally schema.table
    date_column: str | None = None


@dataclass(frozen=True)
class Access:
    users: dict = field(default_factory=dict)
    tables: dict = field(default_factory=dict)

    def find_user(self, email):
        return self.users.get((email or "").strip().lower())


def load_access(path):
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    tables = {}
    for name, t in raw.get("tables", {}).items():
        if not name.isidentifier() or not t.get("columns"):
            raise StudioError(f"Table '{name}' needs a simple name and a list of columns.")
        date_column = t.get("date_column")
        if date_column and date_column not in t["columns"]:
            raise StudioError(f"The date_column of '{name}' must be one of its columns.")
        tables[name] = DataTable(name, tuple(t["columns"]), t.get("source", name), date_column)

    users = {}
    for email, u in raw.get("users", {}).items():
        if u.get("role") not in ROLES:
            raise StudioError(f"The role of {email} must be one of: {', '.join(ROLES)}.")
        unknown = set(u.get("tables", [])) - set(tables)
        if unknown:
            raise StudioError(f"{email} has access to unknown tables: {', '.join(sorted(unknown))}.")
        users[email.strip().lower()] = User(
            email.strip().lower(), u.get("name", email), u["role"], frozenset(u.get("tables", [])))
    return Access(users, tables)
