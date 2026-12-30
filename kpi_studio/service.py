"""Everything the app can do. Each action checks the user's rights here, not in the screens,
and is written to the audit log."""

import hashlib
from datetime import datetime, timezone

from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError

from kpi_studio import sandbox
from kpi_studio.data import describe, read_table
from kpi_studio.errors import Denied, StudioError
from kpi_studio.models import audit_log, decisions, formula_versions, kpi_values
from kpi_studio.sandbox import ScriptError


def now():
    return datetime.now(timezone.utc)


def as_utc(when):
    """SQLite returns times without a zone. They are always stored as UTC."""
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)


class Studio:
    def __init__(self, engine, data_engine, access, runner=None):
        self.engine, self.data_engine, self.access = engine, data_engine, access
        self.runner = runner  # see sandbox.run_jobs

    # ------------------------------------------------------------ checks ---

    def _log(self, connection, user, action, target="", **details):
        connection.execute(insert(audit_log).values(
            at=now(), user=user.email, action=action, target=target[:100], details=details))

    def _deny(self, user, action, target, message):
        with self.engine.begin() as connection:
            self._log(connection, user, "denied", target, tried=action)
        raise Denied(message)

    def _need_role(self, user, role, action, target=""):
        if not user.has_role(role):
            self._deny(user, action, target, f"You need the {role} role to do this.")

    def _need_tables(self, user, tables, action, target=""):
        if not tables or not user.can_use(tables):
            self._deny(user, action, target, "You don't have access to all of these tables.")

    def log_login(self, user):
        with self.engine.begin() as connection:
            self._log(connection, user, "login")

    # ----------------------------------------------------------- reading ---

    def _versions(self, connection, name=None):
        """Every version with its decision, newest first."""
        v, d = formula_versions, decisions
        query = select(v, d.c.decision, d.c.decided_by, d.c.decided_at, d.c.note.label("decision_note")).select_from(
            v.outerjoin(d, (v.c.name == d.c.name) & (v.c.version == d.c.version))).order_by(v.c.version.desc())
        if name is not None:
            query = query.where(v.c.name == name)
        rows = [dict(row) for row in connection.execute(query).mappings()]
        for row in rows:
            row["created_at"] = as_utc(row["created_at"])
        return rows

    @staticmethod
    def _summary(versions):
        official = next((v for v in versions if v["decision"] == "approved"), None)
        official_number = official["version"] if official else 0
        for v in versions:
            v["status"] = ("official" if v is official else v["decision"] or
                           ("pending" if v["version"] > official_number else "replaced"))
        return {"name": versions[0]["name"], "versions": versions, "latest": versions[0], "official": official,
                "pending": [v for v in versions if v["status"] == "pending"]}

    def formulas(self, user):
        """The formulas this user may see: only those whose tables they can all use."""
        by_name = {}
        with self.engine.connect() as connection:
            for row in self._versions(connection):
                by_name.setdefault(row["name"], []).append(row)
        visible = [self._summary(v) for v in by_name.values() if all(user.can_use(x["tables"]) for x in v)]
        return sorted(visible, key=lambda f: f["versions"][-1]["id"])

    def formula(self, user, name, action="open"):
        with self.engine.connect() as connection:
            versions = self._versions(connection, name)
        if not versions or not all(user.can_use(v["tables"]) for v in versions):
            self._deny(user, action, name, "This formula doesn't exist or you don't have access to it.")
        return self._summary(versions)

    def values(self, user, name):
        self.formula(user, name)
        t = kpi_values
        with self.engine.connect() as connection:
            rows = connection.execute(select(t).where(t.c.name == name).order_by(t.c.recorded_at, t.c.id))
            return [{**row, "recorded_at": as_utc(row["recorded_at"])} for row in rows.mappings()]

    def audit(self, user, limit=500):
        self._need_role(user, "approver", "read audit log")
        with self.engine.connect() as connection:
            rows = connection.execute(select(audit_log).order_by(audit_log.c.id.desc()).limit(limit))
            return [{**row, "at": as_utc(row["at"])} for row in rows.mappings()]

    def preview(self, user, table):
        self._need_tables(user, [table], "preview", table)
        return read_table(self.data_engine, self.access.tables[table], limit=3)

    # ----------------------------------------------------------- running ---

    def _run(self, user, code, tables, action, target=""):
        """Run a formula as this user. Logs that it ran, but never the data or error text."""
        self._need_tables(user, tables, action, target)
        details = {"tables": sorted(tables), "code_sha256": hashlib.sha256(code.encode()).hexdigest()}
        try:
            sandbox.check_script(code)
            data = {t: read_table(self.data_engine, self.access.tables[t]) for t in tables}
            result = sandbox.run_formula(code, data, self.runner)
        except (ScriptError, StudioError):
            with self.engine.begin() as connection:
                self._log(connection, user, action, target, **details, result="failed")
            raise
        with self.engine.begin() as connection:
            self._log(connection, user, action, target, **details, result="ok")
        return result, data

    def test(self, user, code, tables, name=""):
        self._need_role(user, "editor", "test", name)
        return self._run(user, code, tables, "test", name)[0]

    def compare(self, user, name, version):
        """(official result or None, this version's result), both on today's data."""
        formula = self.formula(user, name, "compare")
        self._need_role(user, "approver", "compare", name)
        candidate = self._pick(formula, version)
        new = self._run(user, candidate["code"], candidate["tables"], "test", name)[0]
        old = formula["official"]
        return (self._run(user, old["code"], old["tables"], "test", name)[0] if old else None), new

    def run_report(self, user, name):
        official = self.formula(user, name, "run report")["official"]
        if not official:
            raise StudioError("This report has no approved formula yet.")
        return self._run(user, official["code"], official["tables"], "run report", name)[0]

    def record(self, user, name):
        """Calculate the KPI with its official formula and store the value for good."""
        formula = self.formula(user, name, "record")
        self._need_role(user, "editor", "record", name)
        official = formula["official"]
        if not official or official["kind"] != "number":
            raise StudioError("There is no approved KPI formula to record yet.")
        value, data = self._run(user, official["code"], official["tables"], "calculate", name)
        if not isinstance(value, float):
            raise StudioError("The formula returned a table instead of a number.")
        used = {t: describe(self.access.tables[t], df) for t, df in data.items()}
        with self.engine.begin() as connection:
            connection.execute(insert(kpi_values).values(
                name=name, version=official["version"], value=value, data_used=used,
                recorded_by=user.email, recorded_at=now()))
            self._log(connection, user, "record", name, version=official["version"])
        return value

    # ---------------------------------------------------------- changing ---

    @staticmethod
    def _pick(formula, version):
        for v in formula["versions"]:
            if v["version"] == version:
                return v
        raise StudioError("This version doesn't exist.")

    def save(self, user, name, base_version, unit, tables, code, note):
        """Save a new version. It waits for approval before it is used. Returns its number."""
        self._need_role(user, "editor", "save", name)
        name, note, unit = name.strip(), note.strip(), unit.strip()
        if not name or not note:
            raise StudioError("Fill in the name and the note first.")
        if len(name) > 60 or len(note) > 200 or len(unit) > 10 or len(code) > 20_000:
            raise StudioError("The name, note, unit or formula is too long.")
        latest = self.formula(user, name, "save")["latest"] if base_version else None
        if latest is None:
            with self.engine.connect() as connection:
                taken = connection.scalar(select(func.count()).select_from(formula_versions).where(
                    func.lower(formula_versions.c.name) == name.lower()))
            if taken:
                raise StudioError(f"“{name}” is not available. Use another name.")
        elif latest["version"] != base_version:
            raise StudioError("Someone else saved a newer version first. Copy your code, then load it.")
        elif (code, sorted(tables), unit) == (latest["code"], sorted(latest["tables"]), latest["unit"]):
            raise StudioError("Nothing changed, so there is nothing to save.")

        result = self._run(user, code, tables, "test", name)[0]  # a broken formula is never saved
        kind = "number" if isinstance(result, float) else "table"
        if latest and kind != latest["kind"]:
            raise StudioError(f"This formula used to return a {latest['kind']} and now returns a {kind}. "
                              "Save it as a new formula instead.")
        return self._add_version(user, name, base_version + 1, "save", kind=kind, unit=unit,
                                 tables=sorted(tables), code=code, note=note)

    def restore(self, user, name, version):
        """Copy an old version to a new one, which then needs approval like any change."""
        formula = self.formula(user, name, "restore")
        self._need_role(user, "editor", "restore", name)
        old = self._pick(formula, version)
        return self._add_version(user, name, formula["latest"]["version"] + 1, "restore",
                                 kind=old["kind"], unit=old["unit"], tables=old["tables"],
                                 code=old["code"], note=f"Restored v{version}")

    def _add_version(self, user, name, version, action, **values):
        try:
            with self.engine.begin() as connection:
                connection.execute(insert(formula_versions).values(
                    name=name, version=version, author=user.email, created_at=now(), **values))
                self._log(connection, user, action, name, version=version)
        except IntegrityError:  # two people saved at the same moment
            raise StudioError("Someone else saved a newer version first. Copy your code, then load it.") from None
        return version

    def decide(self, user, name, version, decision, note=""):
        """Approve or reject a pending version. Nobody can decide on their own work."""
        formula = self.formula(user, name, "decide")
        self._need_role(user, "approver", "decide", name)
        candidate = self._pick(formula, version)
        if candidate["author"] == user.email:
            self._deny(user, "decide", name, "You can't approve or reject your own formula.")
        if candidate["status"] != "pending":
            raise StudioError(f"This version is no longer pending. It is {candidate['status']}.")
        if decision not in ("approved", "rejected"):
            raise StudioError("Choose approved or rejected.")
        if decision == "rejected" and not note.strip():
            raise StudioError("Add a short reason, so the author knows what to change.")
        try:
            with self.engine.begin() as connection:
                connection.execute(insert(decisions).values(
                    name=name, version=version, decision=decision, note=note.strip()[:200],
                    decided_by=user.email, decided_at=now()))
                self._log(connection, user, decision, name, version=version)
        except IntegrityError:
            raise StudioError("Someone else already decided on this version.") from None
