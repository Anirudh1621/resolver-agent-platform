"""Management of the sample collections service used for bug investigation and resolution.

Layout (under data/):
  prod/collections_service/        "production": the agent can READ code, config, logs, DB, API.
  workspaces/case-N/attempt-M/     isolated copies where the agent applies candidate fixes and runs tests.

The agent can never write to prod. Only a human merge (engineer approval of a PR) deploys a
workspace change to prod.

Running AI-written code (run_tests): the test suite runs in a child process with a minimal environment (no API
keys or other secrets from the server's environment), its own process group (the whole tree is killed on timeout),
a cap on captured output and, on Linux, CPU / memory / file-size limits. This contains accidents and keeps secrets
out of reach; it is NOT a security boundary against hostile code (no network or filesystem isolation). See
docs/LIMITATIONS.md for what a multi-tenant deployment would need (a throwaway container per test run).
"""
import difflib
import importlib
import json
import os
import posixpath
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from resolver import config

_import_lock = threading.Lock()
_app_cache: dict = {}
# seed.py generates the demo data (it effectively contains the answer key), so it is not part of "production".
COPY_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", "seed.py")
# Environment variables a test run may inherit: what Python, pytest and the OS need, nothing else.
TEST_ENV_KEYS = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
                 "LANG", "LC_ALL", "LC_CTYPE", "TZ")
TEST_OUTPUT_MAX_BYTES = 200_000
# Applied in the child before the AI-written code starts (Linux/macOS), then the child re-executes Python with the
# remaining arguments. Set in the child itself, because preexec_fn is unsafe in a multi-threaded server.
_LIMITED_EXEC = (
    "import os, resource, sys\n"
    "cpu, mem, fsize = (int(x) for x in sys.argv[1:4])\n"
    "resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))\n"
    "resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))\n"
    "try:\n"
    "    resource.setrlimit(resource.RLIMIT_AS, (mem, mem))\n"
    "except (ValueError, OSError):\n"
    "    pass\n"
    "os.execv(sys.executable, [sys.executable, *sys.argv[4:]])\n"
)
# Runs one GET against a fix attempt's code (cwd = the workspace) on a private copy of the production database.
_PREVIEW_SCRIPT = (
    "import json, sys\n"
    "from fastapi.testclient import TestClient\n"
    "from collections_app.api import create_app\n"
    "app = create_app(db_path=sys.argv[1], settings_path=sys.argv[2])\n"
    "r = TestClient(app).get(sys.argv[3], params=json.loads(sys.argv[4]))\n"
    "try:\n"
    "    body = r.json()\n"
    "except ValueError:\n"
    "    body = r.text[:2000]\n"
    "print('__PREVIEW__ ' + json.dumps({'status_code': r.status_code, 'body': body}))\n"
)


def ensure_seeded() -> None:
    src = config.settings.sandbox_source
    if not (src / "data" / "collections.db").exists():
        subprocess.run([sys.executable, str(src / "seed.py")], check=True, capture_output=True)


def ensure_prod(reset: bool = False) -> Path:
    ensure_seeded()
    prod = config.settings.prod_sandbox
    if reset and prod.exists():
        shutil.rmtree(prod)
        _app_cache.clear()
    if not prod.exists():
        prod.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(config.settings.sandbox_source, prod, ignore=COPY_IGNORE)
    return prod


def safe_path(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents and p != root.resolve():
        raise ValueError(f"path '{rel}' escapes the service directory")
    return p


def normalize_rel(rel: str) -> str:
    """Canonical service-relative path: 'collections_app/../config/x.json' -> 'config/x.json'.

    Guards (protected folders, merge targets) must compare canonical paths, otherwise '..' or './' segments slip
    past a simple prefix check. Absolute paths and paths that leave the service are rejected."""
    p = posixpath.normpath((rel or "").replace("\\", "/").strip())
    if p in ("", ".", "..") or p.startswith(("/", "../")) or re.match(r"^[A-Za-z]:", p):
        raise ValueError(f"path '{rel}' must be a relative file path inside the service")
    return p


def source_files(root: Path | None = None) -> list[str]:
    root = root or ensure_prod()
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts \
                and p.suffix in (".py", ".json", ".md", ".txt", ".cfg", ".ini", ".toml"):
            out.append(p.relative_to(root).as_posix())
    return out


# ----------------------------------------------------------------- fix workspaces

def create_workspace(case_id: int, attempt_no: int, base: Path | None = None) -> Path:
    ws = config.settings.workspaces_dir / f"case-{case_id}" / f"attempt-{attempt_no}"
    if ws.exists():
        shutil.rmtree(ws)
    ws.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(base or ensure_prod(), ws,
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", "data", "logs"))
    return ws


def apply_edits(ws: Path, edits: list[dict], new_files: list[dict]) -> list[str]:
    """Apply exact find/replace edits. Each `find` must match exactly once. Returns changed files."""
    changed = []
    for i, e in enumerate(edits or []):
        rel = normalize_rel(e["path"])
        path = safe_path(ws, rel)
        if not path.exists():
            raise ValueError(f"edit {i}: file '{e['path']}' does not exist (use new_files to create files)")
        text = path.read_text(encoding="utf-8")
        n = text.count(e["find"])
        if n != 1:
            raise ValueError(f"edit {i}: 'find' text must occur exactly once in {e['path']} (found {n} times). "
                             f"Read the file again and copy the exact text, including indentation.")
        path.write_text(text.replace(e["find"], e["replace"]), encoding="utf-8")
        changed.append(rel)
    for f in new_files or []:
        rel = normalize_rel(f["path"])
        path = safe_path(ws, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f["content"], encoding="utf-8")
        changed.append(rel)
    return sorted(set(changed))


def diff_against_prod(ws: Path, changed: list[str]) -> str:
    prod = ensure_prod()
    chunks = []
    for rel in changed:
        old_p, new_p = prod / rel, ws / rel
        old = old_p.read_text(encoding="utf-8").splitlines(keepends=True) if old_p.exists() else []
        new = new_p.read_text(encoding="utf-8").splitlines(keepends=True) if new_p.exists() else []
        chunks.append("".join(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}")))
    return "\n".join(chunks)


def _test_env(ws: Path) -> dict[str, str]:
    """The environment AI-written code runs with: enough for Python and pytest, never the server's secrets."""
    env = {k: os.environ[k] for k in TEST_ENV_KEYS if k in os.environ}
    env.update({"HOME": str(ws), "USERPROFILE": str(ws), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the test process and anything it started (a test may spawn helpers that would outlive a plain kill)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass
    proc.wait()


def _run_isolated(ws: Path, py_args: list[str], timeout_s: int) -> tuple[int | None, str]:
    """Run `python <py_args>` in a workspace the way AI-written code runs here: its own process (group), the scrubbed
    environment, resource limits on Linux/macOS, output capped. Returns (exit code, or None on timeout; output)."""
    if os.name == "nt":
        cmd = [sys.executable, *py_args]
        extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    else:  # CPU seconds, address space, largest file the code may write
        cmd = [sys.executable, "-c", _LIMITED_EXEC, str(timeout_s + 5), str(2 ** 30), str(64 * 2 ** 20), *py_args]
        extra = {"start_new_session": True}
    with tempfile.TemporaryFile() as out_file:
        proc = subprocess.Popen(cmd, cwd=ws, env=_test_env(ws), stdin=subprocess.DEVNULL, stdout=out_file,
                                stderr=subprocess.STDOUT, **extra)
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            return None, ""
        size = out_file.seek(0, os.SEEK_END)
        out_file.seek(max(0, size - TEST_OUTPUT_MAX_BYTES))
        out = out_file.read().decode("utf-8", errors="replace").strip()
    if size > TEST_OUTPUT_MAX_BYTES:
        out = f"[output truncated: showing the last {TEST_OUTPUT_MAX_BYTES} of {size} bytes]\n" + out
    return code, out


def run_tests(ws: Path, timeout_s: int | None = None) -> tuple[str, str]:
    """Run the service test suite in the workspace. Returns (status, output)."""
    timeout_s = timeout_s or config.settings.test_timeout_s
    code, out = _run_isolated(ws, ["-m", "pytest", "-q", "-rf", "--no-header", "-p", "no:cacheprovider"], timeout_s)
    if code is None:
        return "error", f"test run timed out after {timeout_s}s (the test processes were stopped)"
    if code == 0:
        return "passed", out
    if code == 1:
        return "failed", out
    return "error", out


class PreviewError(Exception):
    """A fix attempt's code could not serve the request (it crashed, timed out or printed no result)."""


def preview_api(ws: Path, path: str, params: dict, timeout_s: int = 30) -> dict:
    """Run one GET against a fix attempt's code before anyone merges it, on a private copy of the production
    database, isolated like a test run. Lets the agent check the outcome (does the fixed dashboard now match the
    ledger?) and not only whether the tests pass. Nothing here can change production."""
    tmp = Path(tempfile.mkdtemp(prefix="preview-", dir=ws.parent))
    try:
        src = sqlite3.connect(f"file:{(ensure_prod() / 'data' / 'collections.db').as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(tmp / "collections.db")
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()
        code, out = _run_isolated(ws, ["-W", "ignore", "-c", _PREVIEW_SCRIPT, str(tmp / "collections.db"),
                                       str(ws / "config" / "settings.json"), path, json.dumps(params)], timeout_s)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if code is None:
        raise PreviewError(f"the fix attempt's code did not answer within {timeout_s}s")
    for line in reversed(out.splitlines()):
        if line.startswith("__PREVIEW__ "):
            return json.loads(line[len("__PREVIEW__ "):])
    raise PreviewError(f"the fix attempt's code failed on this request:\n{out[-1500:]}")


class MergeError(Exception):
    """A pull request cannot be merged as it stands (its workspace is gone, or production changed under it)."""


def check_mergeable(ws: Path, changed: list[str], reviewed_diff: str) -> None:
    """Optimistic concurrency for merges: the change a reviewer approved must still be the change that lands.

    Merging copies whole files, so if another PR changed the same file after this attempt was prepared, copying
    would silently revert that change. Recomputing the diff against current production detects it."""
    if not ws.is_dir():
        raise MergeError("the fix attempt's workspace no longer exists (was the sample service reset?). Reject this "
                         "pull request and ask the agent to prepare the fix again.")
    if diff_against_prod(ws, changed) != reviewed_diff:
        raise MergeError("production changed since this pull request was prepared (another change touched the same "
                         "files). Merging would overwrite that change. Reject it and ask the agent to rebuild the fix "
                         "on the current code.")


def merge_to_prod(ws: Path, changed: list[str]) -> None:
    """Deploy files changed in a workspace to prod. Called only after a human approves a PR."""
    prod = ensure_prod()
    for rel in changed:
        rel = normalize_rel(rel)
        src, dst = safe_path(ws, rel), safe_path(prod, rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    _app_cache.clear()


# ----------------------------------------------------------------- service API

def service_client():
    """In-process HTTP client for the prod service API (read-only DB connection)."""
    from fastapi.testclient import TestClient

    prod = ensure_prod()
    key = str(prod)
    with _import_lock:
        if key not in _app_cache:
            for name in [m for m in sys.modules if m == "collections_app" or m.startswith("collections_app.")]:
                del sys.modules[name]
            sys.path.insert(0, str(prod))
            try:
                api = importlib.import_module("collections_app.api")
                app = api.create_app(db_path=prod / "data" / "collections.db",
                                     settings_path=prod / "config" / "settings.json")
            finally:
                sys.path.remove(str(prod))
            _app_cache[key] = TestClient(app)
        return _app_cache[key]
