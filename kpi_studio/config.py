"""Settings. KPI_MODE is "demo" (made-up data, no login) or "production".

In production everything is required, so a missing setting stops the app instead of
quietly making it less safe. Each setting can also come from a file: APP_DATABASE_URL_FILE
holds the path of a file with the value, which is how Docker and Kubernetes pass secrets.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from kpi_studio.errors import StudioError

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    demo: bool
    access_file: Path
    app_database_url: str = ""
    data_database_url: str = ""
    runner_url: str = ""
    runner_token: str = ""


def read_setting(name, env):
    if env.get(f"{name}_FILE"):
        return Path(env[f"{name}_FILE"]).read_text(encoding="utf-8").strip()
    return env.get(name, "").strip()


def load_settings(env=None):
    env = os.environ if env is None else env
    mode = env.get("KPI_MODE", "demo")
    names = ("APP_DATABASE_URL", "DATA_DATABASE_URL", "RUNNER_URL", "RUNNER_TOKEN")
    values = {name: read_setting(name, env) for name in names}

    if mode == "demo":
        # The demo has no login, so it must never run next to a real database.
        if values["APP_DATABASE_URL"] or values["DATA_DATABASE_URL"]:
            raise StudioError("A database is configured, but KPI_MODE is demo. Set KPI_MODE=production.")
        return Settings(True, ROOT / "access.demo.toml")
    if mode != "production":
        raise StudioError("KPI_MODE must be demo or production.")

    missing = [name for name, value in values.items() if not value]
    if not env.get("ACCESS_FILE"):
        missing.append("ACCESS_FILE")
    if missing:
        raise StudioError("Missing settings for production: " + ", ".join(missing))
    for name in ("APP_DATABASE_URL", "DATA_DATABASE_URL"):
        if not values[name].startswith("postgresql+psycopg://"):
            raise StudioError(f"{name} must start with postgresql+psycopg://")
    if values["APP_DATABASE_URL"] == values["DATA_DATABASE_URL"]:
        raise StudioError("Use two database users: one for the app's tables, one that only reads data.")
    if len(values["RUNNER_TOKEN"]) < 32:
        raise StudioError("RUNNER_TOKEN must have at least 32 characters.")
    return Settings(False, Path(env["ACCESS_FILE"]), values["APP_DATABASE_URL"],
                    values["DATA_DATABASE_URL"], values["RUNNER_URL"], values["RUNNER_TOKEN"])
