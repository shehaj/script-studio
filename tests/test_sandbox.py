"""Formulas that must work, and attacks that must not."""

import socket
import threading
import time

import pandas as pd
import pytest

from kpi_studio import sandbox
from kpi_studio.sandbox import ScriptError, TableResult, run_formula

SALES = pd.DataFrame({"id": [1, 2, 3, 4], "region": ["N", "S", "N", "E"], "quantity": [1, 2, 3, 4],
                      "price": [10.0, 20.0, 30.0, 40.0], "day": ["2026-01-01", "2026-01-02", "2026-02-01", "2026-02-02"]})
ONE = {"sales": SALES}
TWO = {"sales": SALES, "regions": pd.DataFrame({"region": ["N", "S"], "boss": ["Ana", "Marco"]})}


def body(text):
    return "def transform(df):\n    " + text.replace("; ", "\n    ")


@pytest.mark.parametrize("code, expected", [
    ("return (df['quantity'] * df['price']).sum()", 300.0),
    ("return len(df)", 4.0),
    ("t = 0; t += 2; a, b = 1, 2; return t + a + b", 5.0),
    ("return sum(x * y for x, y in zip([1, 2], [3, 4]))", 11.0),
    ("df.loc[df['quantity'] > 2, 'quantity'] = 0; return df['quantity'].sum()", 3.0),
    ("d = pd.to_datetime(df['day']); return (d > d.max() - pd.Timedelta(days=5)).sum()", 2.0),
    ("return np.where(df['quantity'] > 2, 1, 0).sum()", 2.0),
    ("return np.array([1.0, 2.0, 6.0]).mean()", 3.0),
    ("return df['price'].to_numpy().max()", 40.0),
])
def test_numbers(code, expected):
    assert run_formula(body(code), ONE) == expected


def test_tables():
    result = run_formula(body("return df.groupby('region')['quantity'].sum().to_frame()"), ONE)
    assert isinstance(result, TableResult) and (result.rows, result.columns) == (3, 1)
    assert list(result.preview.columns) == ["region", "quantity"]
    joined = "def transform(tables):\n    return tables['sales'].merge(tables['regions'], on='region')"
    assert run_formula(joined, TWO).rows == 3


def test_odd_tables_can_be_shown():
    assert run_formula(body("return pd.concat([df, df], axis=1)"), ONE).columns == 10
    assert run_formula(body("return pd.DataFrame({'a': [1, 'x', None, [1]]})"), ONE).rows == 4


def test_the_original_data_is_not_changed():
    run_formula(body("df['new'] = 1; return 1"), ONE)
    assert "new" not in SALES


@pytest.mark.parametrize("code, message", [
    ("import os\n" + body("return 1"), "imports are not allowed"),
    (body("return df.__class__"), "private attribute"),
    (body("return open('/etc/passwd')"), "not allowed"),
    (body("return df.to_csv('/tmp/x')"), "not allowed"),
    (body("return df.eval('id + 1')"), "not allowed"),
    (body("return '{0.__class__}'.format(df)"), "not allowed"),
    (body("return __builtins__"), "not allowed"),
    (body("return __import__('os')"), "not allowed"),
    (body("return pd.read_csv('/etc/passwd')"), "not allowed"),
    (body("return pd.io"), "not in the allowed part"),
    (body("return (x for x in [1]).gi_frame"), "not allowed"),
    (body("df.sum = 1; return 1"), "can't assign"),
    (body("df['id'] += 1; return df"), "write it in full"),
    ("class A:\n    pass\n" + body("return 1"), "not allowed"),
    ("x = 1", "must define a function"),
    ("def transform(a, b):\n    return 1", "exactly one argument"),
    ("def transform(:", "Syntax error"),
    (body("return 'text'"), "must return a number or a DataFrame"),
    (body("return True"), "must return a number or a DataFrame"),
    (body("x = 1"), "forget `return`"),
    (body("return df['quantity'].sum() / float('nan')"), "not a usable number"),
    (body("return df['nope']"), "Column or key not found"),
])
def test_rejected_with_a_clear_message(code, message):
    with pytest.raises(ScriptError, match=message):
        run_formula(code, ONE)


def test_several_tables_need_the_tables_argument():
    with pytest.raises(ScriptError, match="several tables"):
        run_formula(body("return 1"), TWO)


@pytest.mark.parametrize("call", [
    "'to_' + 'csv', args=('{folder}/x',)",
    "'to_' + 'pickle', args=('{folder}/x',)",
    "'to_' + 'json', args=('{folder}/x',)",
    "'to_' + 'parquet', args=('{folder}/x',)",
    "'to_' + 'parquet', args=('s3://k:s@b/x?endpoint_override=127.0.0.1:{port}&scheme=http&region=eu',)",
    "'to_' + 'sql', args=('x', 'postgresql+psycopg://u:p@127.0.0.1:{port}/d')",
    "'to_' + 'sql', args=('x', 'sqlite:///{folder}/x')",
    "'to_' + 'csv', args=('http://127.0.0.1:{port}/x',)",
    "'ev' + 'al', args=('1',)",
])
def test_hidden_calls_reach_neither_files_nor_network(call, tmp_path):
    """df.apply can call methods by name, which a check of the text can't see."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.5)
        code = body("df.apply(" + call.format(folder=tmp_path, port=server.getsockname()[1]) + "); return 1")
        with pytest.raises(ScriptError):
            run_formula(code, ONE)
        with pytest.raises(TimeoutError):
            server.accept()
    assert list(tmp_path.iterdir()) == []


def test_endless_loop_is_stopped(monkeypatch):
    started = time.time()
    results = sandbox.run_jobs([(body("while True:; ").rstrip() + "    pass", ONE)], time_limit=3)
    assert "endless loop" in str(results[0]) and time.time() - started < 8


def test_using_too_much_memory_is_stopped():
    with pytest.raises(ScriptError, match="memory"):
        run_formula(body("return len([0] * 10**9)"), ONE)


def test_missing_runner_is_an_error_and_never_runs_locally():
    result = sandbox.run_jobs([(body("return 1"), ONE)], runner=("http://127.0.0.1:9", "x" * 32))[0]
    assert "not available" in str(result)


def test_runner_service(monkeypatch):
    import uvicorn
    monkeypatch.setenv("RUNNER_TOKEN", "t" * 32)
    from kpi_studio.runner_service import app
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}"
    try:
        assert run_formula(body("return len(df)"), ONE, (url, "t" * 32)) == 4.0
        assert run_formula(body("return df"), ONE, (url, "t" * 32)).preview.equals(SALES)
        with pytest.raises(ScriptError, match="not available"):
            run_formula(body("return 1"), ONE, (url, "wrong" * 8))
    finally:
        server.should_exit = True
