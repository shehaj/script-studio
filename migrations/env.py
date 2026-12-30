"""Creates and updates the app's own tables. Run: alembic upgrade head

Uses MIGRATION_DATABASE_URL (or MIGRATION_DATABASE_URL_FILE): the owner of the tables,
never the user the app runs with.
"""

import os

from alembic import context
from sqlalchemy import create_engine

from kpi_studio.config import read_setting
from kpi_studio.models import metadata

url = read_setting("MIGRATION_DATABASE_URL", os.environ)
if not url:
    raise SystemExit("Set MIGRATION_DATABASE_URL first.")

with create_engine(url, hide_parameters=True).connect() as connection:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
