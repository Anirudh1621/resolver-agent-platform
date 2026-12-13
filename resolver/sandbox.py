"""Management of the sample collections service used for bug investigation and resolution.

Layout (under data/):
  prod/collections_service/        "production": the agent can READ code, config, logs, DB, API.
  workspaces/case-N/attempt-M/     isolated copies where the agent applies candidate fixes and runs tests.

The agent can never write to prod. Only a human merge (engineer approval of a PR) deploys a
workspace change to prod.
"""
import difflib
import importlib
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from resolver import config

_import_lock = threading.Lock()
_app_cache: dict = {}
# seed.py generates the demo data (it effectively contains the answer key), so it is not part of "production".
COPY_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", "seed.py")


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
        path = safe_path(ws, e["path"])
        if not path.exists():
            raise ValueError(f"edit {i}: file '{e['path']}' does not exist (use new_files to create files)")
        text = path.read_text(encoding="utf-8")
        n = text.count(e["find"])
        if n != 1:
            raise ValueError(f"edit {i}: 'find' text must occur exactly once in {e['path']} (found {n} times). "
                             f"Read the file again and copy the exact text, including indentation.")
        path.write_text(text.replace(e["find"], e["replace"]), encoding="utf-8")
        changed.append(e["path"])
    for f in new_files or []:
        path = safe_path(ws, f["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f["content"], encoding="utf-8")
        changed.append(f["path"])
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


def run_tests(ws: Path, timeout_s: int | None = None) -> tuple[str, str]:
    """Run the service test suite in the workspace. Returns (status, output)."""
    timeout_s = timeout_s or config.settings.test_timeout_s
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-rf", "--no-header", "-p", "no:cacheprovider"],
            cwd=ws, capture_output=True, text=True, timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return "error", f"test run timed out after {timeout_s}s"
    out = (proc.stdout + "\n" + proc.stderr).strip()
    if proc.returncode == 0:
        return "passed", out
    if proc.returncode == 1:
        return "failed", out
    return "error", out


def merge_to_prod(ws: Path, changed: list[str]) -> None:
    """Deploy files changed in a workspace to prod. Called only after a human approves a PR."""
    prod = ensure_prod()
    for rel in changed:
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
