"""Reads the business tables: only the allowed columns, and never writes."""

import hashlib

import pandas as pd
from sqlalchemy import column, select, table

from kpi_studio.errors import StudioError

MAX_ROWS = 500_000


def _query(data_table):
    schema, _, name = data_table.source.rpartition(".")
    source = table(name, *(column(c) for c in data_table.columns), schema=schema or None)
    return select(*(source.c[c] for c in data_table.columns))


def read_table(engine, data_table, limit=None):
    with engine.connect() as connection:
        df = pd.read_sql(_query(data_table).limit(limit or MAX_ROWS + 1), connection)
    if limit is None and len(df) > MAX_ROWS:
        raise StudioError(f"The table {data_table.name} has more than {MAX_ROWS:,} rows. "
                          "Give the app a smaller view of it instead.")
    return df


def describe(data_table, df):
    """What a KPI value was based on: row count, newest date, and a fingerprint of the data."""
    # Sorted, because a database may return the same rows in another order.
    hashes = sorted(pd.util.hash_pandas_object(df.astype(str), index=False).tolist())
    info = {"rows": len(df), "fingerprint": hashlib.sha256(repr(hashes).encode()).hexdigest()[:16]}
    if data_table.date_column and len(df):
        info["newest"] = str(df[data_table.date_column].max())[:10]
    return info
