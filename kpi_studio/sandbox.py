"""Checks formulas and runs each one in its own short-lived, limited process.

Layers, from outside in:
1. In production, a separate runner container with no internet, no passwords and no database
   (see runner_service.py and compose.yaml).
2. A new process per run, with an empty environment, limits on time, memory and files, and only
   the chosen tables. Data goes in and out as plain bytes, never as Python objects.
3. pandas export methods are removed in that process, and an audit hook blocks other files, the
   network, new programs and imports.
4. RestrictedPython, plus our own rules for pandas.

This file has no imports from the rest of the app, because the process runs it directly.
"""

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import traceback
import urllib.request
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute  # noqa: F401  (loaded now, because imports are blocked later)
from RestrictedPython import compile_restricted_exec
from RestrictedPython.Guards import guarded_iter_unpack_sequence, guarded_unpack_sequence

SCRIPT_FILE = "<script>"
TIME_LIMIT = 10  # seconds per run, including about a second to start
MEMORY_LIMIT = 1024**3
PREVIEW_ROWS = 200
MAX_OUTPUT = 5 * 1024**2

# At most two formulas at once, so a busy moment can't exhaust the server's memory.
_slots = threading.BoundedSemaphore(2)


# ----------------------------------------------------------------- rules ---

class ScriptError(Exception):
    """A problem with the script, worded for the admin."""

    def __init__(self, message, line=None):
        super().__init__(message)
        self.line = line


SAFE_BUILTINS = {
    f.__name__: f
    for f in (abs, all, any, bool, dict, enumerate, filter, float, int, isinstance, len, list,
              map, max, min, range, reversed, round, set, sorted, str, sum, tuple, zip,
              Exception, IndexError, KeyError, TypeError, ValueError, ZeroDivisionError)
}

BLOCKED_NAMES = {
    "breakpoint", "compile", "delattr", "dir", "eval", "exec", "getattr", "globals", "input",
    "locals", "memoryview", "object", "open", "print", "setattr", "super", "type", "vars",
}

# pandas methods starting with "to_" mostly write files, so only these are allowed.
ALLOWED_TO = {
    "to_datetime", "to_dict", "to_frame", "to_list", "to_numeric", "to_numpy", "to_period",
    "to_pydatetime", "to_timedelta", "to_timestamp",
}

BLOCKED_ATTRS = {
    "eval", "query", "style", "plot", "hist", "boxplot",         # run code or draw
    "format", "format_map",                                      # can reach dunders via strings
    "ctypes", "dump", "dumps", "tofile",                         # numpy memory and files
    "gi_frame", "gi_code", "cr_frame", "cr_code", "ag_frame", "ag_code",
    "tb_frame", "tb_next", "f_back", "f_builtins", "f_code", "f_globals", "f_locals",
}

ASSIGNABLE_ATTRS = {"columns", "index", "name", "names"}


def safe_modules():
    """Small pd and np stand-ins. The real modules expose file, network and OS access."""
    # Wrapped so formulas can't reach (and modify) the real classes.
    safe_pd = SimpleNamespace(
        DataFrame=lambda *a, **k: pd.DataFrame(*a, **k),
        Series=lambda *a, **k: pd.Series(*a, **k),
        NA=pd.NA,
        NaT=pd.NaT,
        **{n: getattr(pd, n) for n in (
            "concat", "crosstab", "cut", "date_range", "get_dummies", "isna", "melt", "merge",
            "notna", "pivot_table", "qcut", "to_datetime", "to_numeric", "to_timedelta",
            "Timedelta", "Timestamp")},
    )
    safe_np = SimpleNamespace(**{n: getattr(np, n) for n in (
        "abs", "arange", "array", "ceil", "clip", "exp", "floor", "inf", "isnan", "log", "log10",
        "log1p", "maximum", "mean", "median", "minimum", "nan", "percentile", "round", "select",
        "sqrt", "std", "sum", "where", "zeros", "ones")})
    return safe_pd, safe_np


def check_script(code):
    """Reject disallowed code before anything runs.

    Two passes: our own rules (clear messages, pandas-specific), then RestrictedPython.
    Returns the compiled script and whether it asks for all tables (`transform(tables)`).
    """
    try:
        tree = ast.parse(code, filename=SCRIPT_FILE)
    except SyntaxError as e:
        where = f" on line {e.lineno}" if e.lineno else ""
        raise ScriptError(f"Syntax error{where}: {e.msg}", e.lineno) from None
    except (ValueError, RecursionError, MemoryError):
        raise ScriptError("The script could not be parsed.") from None

    def reject(node, message):
        raise ScriptError(f"Line {node.lineno}: {message}", node.lineno)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            reject(node, "imports are not allowed. pd and np are already available.")
        if isinstance(node, (ast.ClassDef, ast.Match, ast.AsyncFunctionDef)):
            reject(node, "classes, match statements and async functions are not allowed.")
        if isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in BLOCKED_NAMES:
                reject(node, f"`{node.id}` is not allowed.")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            # df.apply("name") calls methods by name, so text can reach dunders too.
            reject(node, "text containing a double underscore is not allowed.")
        if isinstance(node, ast.AugAssign) and not isinstance(node.target, ast.Name):
            reject(node, 'write it in full, like df["x"] = df["x"] + 1, instead of df["x"] += 1.')
        if isinstance(node, ast.AnnAssign):
            reject(node, "type hints on variables are not supported. Write x = 1 instead of x: int = 1.")
        if isinstance(node, ast.Attribute):
            attr = node.attr
            if attr.startswith("_"):
                reject(node, f"private attribute `.{attr}` is not allowed.")
            if (attr in BLOCKED_ATTRS or attr.startswith("read_")
                    or (attr.startswith("to_") and attr not in ALLOWED_TO)):
                reject(node, f'`.{attr}` is not allowed. If it is a column, use df["{attr}"].')
            if not isinstance(node.ctx, ast.Load) and attr not in ASSIGNABLE_ATTRS:
                reject(node, f'can\'t assign to `.{attr}`. For a column, use df["{attr}"] = ...')

    func = next((n for n in reversed(tree.body)
                 if isinstance(n, ast.FunctionDef) and n.name == "transform"), None)
    if func is None:
        raise ScriptError("The script must define a function called `transform(df)` or `transform(tables)`.")
    a = func.args
    required = len(a.posonlyargs) + len(a.args) - len(a.defaults)
    if required != 1 or any(d is None for d in a.kw_defaults):
        raise ScriptError("`transform` must take exactly one argument: `df` or `tables`.")
    wants_tables = (a.posonlyargs + a.args)[0].arg == "tables"

    compiled = compile_restricted_exec(code, SCRIPT_FILE)
    if compiled.errors:
        line = re.match(r"Line (\d+)", compiled.errors[0])
        raise ScriptError(compiled.errors[0], int(line[1]) if line else None)
    return compiled.code, wants_tables


# --------------------------------------------- inside the separate process ---

def guarded_getattr(obj, name):
    """Checks every attribute access again while the formula runs."""
    if (not isinstance(name, str) or name.startswith("_") or name in BLOCKED_ATTRS
            or name.startswith("read_") or (name.startswith("to_") and name not in ALLOWED_TO)):
        raise AttributeError(f"`.{name}` is not allowed")
    return getattr(obj, name)


class GuardedWrite:
    """Lets formulas write items (df["x"] = ...) and a few safe attributes, nothing else."""

    __slots__ = ("_target",)

    def __init__(self, target):
        object.__setattr__(self, "_target", target)

    def __setitem__(self, key, value):
        object.__getattribute__(self, "_target")[key] = value

    def __delitem__(self, key):
        del object.__getattribute__(self, "_target")[key]

    def __setattr__(self, name, value):
        if name not in ASSIGNABLE_ATTRS:
            raise AttributeError(f"can't assign to `.{name}`")
        setattr(object.__getattribute__(self, "_target"), name, value)


INPLACE = {
    "+=": lambda a, b: a + b, "-=": lambda a, b: a - b, "*=": lambda a, b: a * b,
    "/=": lambda a, b: a / b, "//=": lambda a, b: a // b, "%=": lambda a, b: a % b,
    "**=": lambda a, b: a ** b, "&=": lambda a, b: a & b, "|=": lambda a, b: a | b,
}


def guarded_inplace(op, a, b):
    if op not in INPLACE:
        raise TypeError(f"`{op}` is not allowed")
    return INPLACE[op](a, b)


# pandas methods that write files, open network connections or run text as code. Rules on the
# formula's text can't catch every way to call them, such as df.apply("to_" + "csv").
REMOVED_METHODS = (
    "to_clipboard", "to_csv", "to_excel", "to_feather", "to_gbq", "to_hdf", "to_html", "to_iceberg",
    "to_json", "to_latex", "to_markdown", "to_orc", "to_parquet", "to_pickle", "to_sql", "to_stata",
    "to_xarray", "to_xml", "eval", "query", "plot", "hist", "boxplot", "style",
)

# Everything a formula may still need to import while it runs. Database drivers and pyarrow's
# file systems are left out on purpose: they are written in C and skip Python's own checks.
IMPORTABLE = {"pandas", "numpy", "dateutil", "tzdata"} | (set(sys.stdlib_module_names) - {
    "ctypes", "_ctypes", "socket", "_socket", "ssl", "_ssl", "sqlite3", "_sqlite3", "subprocess",
    "_posixsubprocess", "multiprocessing", "_multiprocessing", "asyncio", "http", "urllib", "ftplib",
    "smtplib", "pickle", "marshal", "shelve", "importlib", "runpy", "code", "pty"})


def remove_pandas_exports():
    """Safe to do here, because this process only lives for one request."""
    def removed(*args, **kwargs):
        raise PermissionError("exporting data and running text as code are not allowed")

    for cls in (pd.DataFrame, pd.Series, pd.Index, pd.MultiIndex):
        for name in REMOVED_METHODS:
            if hasattr(cls, name):
                setattr(cls, name, removed)


def lock_down():
    """Limit this process for good. Called after the data is read and before any formula runs."""
    # Load the parts of pyarrow that pandas normally imports on first use.
    pa.Table.from_pandas(pd.DataFrame({"a": ["x"], "b": [pd.Timestamp("2026-01-01")]})).to_pandas()
    remove_pandas_exports()
    try:
        import resource
    except ImportError:  # Windows, for local development only
        resource = None
    if resource:
        for name, limit in (("RLIMIT_AS", MEMORY_LIMIT), ("RLIMIT_FSIZE", 0), ("RLIMIT_CORE", 0)):
            try:
                resource.setrlimit(getattr(resource, name), (limit, limit))
            except (ValueError, OSError):  # macOS doesn't support a memory limit
                pass

    libraries = tuple({os.path.realpath(p) + os.sep for p in (sys.prefix, sys.base_prefix)}
                      | {os.path.dirname(os.path.realpath(os.__file__)) + os.sep})
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    blocked = ("socket.", "subprocess.", "shutil.", "sqlite3.", "ctypes.", "os.system", "os.exec",
               "os.fork", "os.posix_spawn", "os.spawn", "os.remove", "os.rename", "os.rmdir",
               "os.mkdir", "os.putenv", "os.chmod", "os.chown", "os.link", "os.symlink",
               "os.truncate", "os.kill", "pty.")
    realpath = os.path.realpath

    def hook(event, args):
        if event == "open":
            # pandas may still load parts of itself, so only library files can be read.
            path, _, flags = args
            if (not (flags or 0) & write_flags and isinstance(path, (str, bytes))
                    and realpath(os.fsdecode(path)).startswith(libraries)):
                return
        elif event == "import":
            if args[0].partition(".")[0] in IMPORTABLE:
                return
        elif not event.startswith(blocked):
            return
        raise PermissionError("formulas can't open files, use the network or load other packages")

    sys.addaudithook(hook)


def explain(error):
    """Turn a script's exception into one readable ScriptError, with its line number."""
    lines = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == SCRIPT_FILE]
    line = lines[-1] if lines else None
    where = f" (line {line})" if line else ""
    if isinstance(error, KeyError):
        return ScriptError(f"Column or key not found: {error}{where}", line)
    if isinstance(error, AttributeError) and isinstance(error.obj, SimpleNamespace):
        return ScriptError(f"`{error.name}` is not in the allowed part of pandas/numpy{where}", line)
    return ScriptError(f"{type(error).__name__}: {error}{where}", line)


def import_for_numpy(name, *args, **kwargs):
    """numpy looks this up when it loads a part of itself on first use, as in array.sum().

    Formulas can't call it: they can't contain import or any name with a double underscore.
    """
    if name.partition(".")[0] != "numpy":
        raise ImportError("imports are not allowed")
    return __import__(name, *args, **kwargs)


def execute(code, data):
    """Run one formula and return a finite float or a DataFrame."""
    compiled, wants_tables = check_script(code)
    if not wants_tables and len(data) != 1:
        raise ScriptError("You picked several tables, so the function must be `transform(tables)`. "
                          'Then use tables["sales"], tables["customers"] and so on.')
    copies = {name: df.copy(deep=True) for name, df in data.items()}
    argument = copies if wants_tables else next(iter(copies.values()))

    safe_pd, safe_np = safe_modules()
    env = {
        "__builtins__": {**SAFE_BUILTINS, "__import__": import_for_numpy, "_getattr_": guarded_getattr, "_write_": GuardedWrite,
                         "_getitem_": lambda obj, key: obj[key], "_getiter_": iter,
                         "_inplacevar_": guarded_inplace,
                         "_unpack_sequence_": guarded_unpack_sequence,
                         "_iter_unpack_sequence_": guarded_iter_unpack_sequence},
        "pd": safe_pd, "np": safe_np,
    }
    try:
        exec(compiled, env)
        result = env["transform"](argument)
    except MemoryError:
        raise ScriptError("The formula needed too much memory.") from None
    except Exception as e:
        raise explain(e) from None

    if isinstance(result, pd.DataFrame):
        return result
    if isinstance(result, (int, float, np.integer, np.floating)) and not isinstance(result, bool):
        if not np.isfinite(result):
            raise ScriptError("The result is not a usable number (empty or infinite). "
                              "Check for a division by zero or a filter that matches nothing.")
        return float(result)
    hint = " Did you forget `return`?" if result is None else ""
    raise ScriptError(f"`transform` must return a number or a DataFrame, "
                      f"but it returned {type(result).__name__}.{hint}")


def to_arrow(df):
    """The first rows as Arrow bytes. Keeps a named index, and falls back to text for odd values."""
    head = df.head(PREVIEW_ROWS)
    if any(name is not None for name in head.index.names):
        try:
            head = head.reset_index()
        except ValueError:  # the index name is already a column
            pass
    names = []
    for column in head.columns:
        name = str(column)
        while name in names:
            name += "_2"
        names.append(name)
    head = head.set_axis(names, axis=1)
    try:
        table = pa.Table.from_pandas(head, preserve_index=False, nthreads=1)
    except (pa.ArrowException, TypeError, ValueError, OverflowError):
        table = pa.Table.from_pandas(head.astype(str), preserve_index=False, nthreads=1)
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue().to_pybytes()


def child_main():
    """Read jobs, run them, and write one JSON line of results plus Arrow tables."""
    jobs = decode_jobs(sys.stdin.buffer.read())
    output = sys.stdout.buffer
    lock_down()
    results, blobs = [], []
    for code, data in jobs:
        try:
            result = execute(code, data)
            if isinstance(result, float):
                results.append({"number": result})
            else:
                blob = to_arrow(result)
                results.append({"rows": len(result), "columns": len(result.columns), "bytes": len(blob)})
                blobs.append(blob)
        except ScriptError as e:
            results.append({"error": str(e)[:2000], "line": e.line})
        except Exception as e:
            results.append({"error": f"The result could not be read: {type(e).__name__}", "line": None})
    output.write(json.dumps(results).encode() + b"\n" + b"".join(blobs))
    output.flush()


# --------------------------------------------------------- used by the app ---

class TableResult:
    """A table returned by a formula: the full size and the first rows."""

    def __init__(self, rows, columns, preview):
        self.rows, self.columns, self.preview = rows, columns, preview


def encode_jobs(jobs):
    """[(code, {table name: DataFrame})] as one JSON line plus Arrow tables."""
    header, blobs = [], []
    for code, data in jobs:
        tables = []
        for name, df in data.items():
            table = pa.Table.from_pandas(df, preserve_index=False)
            sink = pa.BufferOutputStream()
            with pa.ipc.new_stream(sink, table.schema) as writer:
                writer.write_table(table)
            blobs.append(sink.getvalue().to_pybytes())
            tables.append({"name": name, "bytes": len(blobs[-1])})
        header.append({"code": code, "tables": tables})
    return json.dumps(header).encode() + b"\n" + b"".join(blobs)


def decode_jobs(payload):
    start = payload.index(b"\n") + 1
    jobs = []
    for job in json.loads(payload[:start]):
        data = {}
        for table in job["tables"]:
            blob = payload[start:start + table["bytes"]]
            start += table["bytes"]
            data[table["name"]] = pa.ipc.open_stream(blob).read_all().to_pandas()
        jobs.append((job["code"], data))
    return jobs


def failure(message):
    """The same error for every job, in the format decode_results reads."""
    return json.dumps({"failed": message}).encode() + b"\n"


def run_process(payload, time_limit):
    """Run encoded jobs in one new process and return its encoded results."""
    env = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "ARROW_DEFAULT_MEMORY_POOL": "system"}  # the default pool reserves 1 GB upfront
    if sys.platform == "win32":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
    with _slots, tempfile.TemporaryDirectory() as empty_folder:
        try:
            done = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)],
                                  input=payload, capture_output=True, env=env,
                                  cwd=empty_folder, timeout=time_limit)
        except subprocess.TimeoutExpired:
            return failure(f"Stopped after {time_limit} seconds. Check for an endless loop.")
    if done.returncode != 0 or b"\n" not in done.stdout or len(done.stdout) > MAX_OUTPUT:
        # Only the exit code: the process's own error text could contain data.
        print("Formula process failed with exit code", done.returncode, file=sys.stderr)
        return failure("The formula was stopped. It probably used too much memory "
                       "or returned too much data.")
    return done.stdout


def run_remote(payload, time_limit, runner):
    """Send encoded jobs to the runner container."""
    url, token = runner
    request = urllib.request.Request(
        url.rstrip("/") + "/run", data=payload, method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        # Extra time, because the request may first wait for a free slot.
        with opener.open(request, timeout=time_limit * 3 + 5) as response:
            return response.read(MAX_OUTPUT + 1)
    except OSError as e:
        print("Runner request failed:", type(e).__name__, e, file=sys.stderr)
        return failure("The formula runner is not available right now. Try again in a moment.")


def decode_results(output, count):
    header, _, rest = output.partition(b"\n")
    items = json.loads(header)
    if isinstance(items, dict):
        return [ScriptError(items["failed"])] * count
    results = []
    for item in items:
        if "error" in item:
            results.append(ScriptError(item["error"], item["line"]))
        elif "number" in item:
            results.append(float(item["number"]))
        else:
            blob, rest = rest[:item["bytes"]], rest[item["bytes"]:]
            preview = pa.ipc.open_stream(blob).read_all().to_pandas()
            results.append(TableResult(item["rows"], item["columns"], preview))
    return results


def run_jobs(jobs, time_limit=TIME_LIMIT, runner=None):
    """Run [(code, {table name: DataFrame})]. Returns a float, TableResult or ScriptError per job.

    runner: (address, token) of the runner container, or None for a local process.
    """
    payload = encode_jobs(jobs)
    output = run_remote(payload, time_limit, runner) if runner else run_process(payload, time_limit)
    return decode_results(output, len(jobs))


def run_formula(code, data, runner=None):
    """Run one formula. Returns a float or TableResult, or raises ScriptError."""
    check_script(code)  # quick answer for obvious problems, without starting a process
    result = run_jobs([(code, data)], runner=runner)[0]
    if isinstance(result, ScriptError):
        raise result
    return result


if __name__ == "__main__":
    child_main()
