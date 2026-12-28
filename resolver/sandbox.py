"""Management of the sample collections service used for bug investigation and resolution.

Layout (under data/):
  prod/collections_service/        "production": the agent can READ code, config, logs, DB, API.
  workspaces/case-N/attempt-M/     isolated copies where the agent applies candidate fixes and runs tests.

The agent can never write to prod. Only a human merge (engineer approval of a PR) deploys a
workspace change to prod.

Running service code: AI-written fixes (tests, previews, verification) AND the production service itself (whose
code includes merged AI-written fixes) run in a child process with a minimal environment (no API keys or other
secrets from the server's environment), its own process group (the whole tree is killed on timeout), a cap on
captured output, a throwaway copy of the database and, on Linux/macOS, CPU / memory / file-size limits. Service code
never runs inside the server process. This contains accidents and keeps secrets out of reach; it is NOT a security
boundary against hostile code (no network or filesystem isolation), which is why public mode disables execution
(see docs/LIMITATIONS.md for what a multi-tenant deployment would need: a throwaway container per run).
"""
import base64
import difflib
import json
import logging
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
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path

from resolver import config, integrity, knowledge

log = logging.getLogger(__name__)

# seed.py generates the demo data (it effectively contains the answer key), so it is not part of "production".
COPY_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", "seed.py", "*.part")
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
    "    body = r.text if len(r.text) <= 2000 else r.text[:2000] + f' [... {len(r.text) - 2000} characters left out ...]'\n"
    "print('__PREVIEW__ ' + json.dumps({'status_code': r.status_code, 'body': body}))\n"
)


def ensure_seeded() -> None:
    """Create the sample database and log if they do not exist yet; never touch them if they do.

    Several processes may start at the same moment on a fresh installation (server workers, tests, evaluations). Each
    builds in a temporary folder of its own and then publishes the finished files; the first one wins and the others
    drop their identical copy. So nobody sees a half-built database, and there is no lock that a crash could leave
    behind. The database is published last: once it is there, everything is there."""
    src = config.settings.sandbox_source
    if (src / "data" / "collections.db").exists():
        return
    with tempfile.TemporaryDirectory(prefix="resolver-seed-", ignore_cleanup_errors=True) as tmp:
        build = Path(tmp) / "service"
        shutil.copytree(src, build, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "data", "logs", "tests"))
        done = subprocess.run([sys.executable, str(build / "seed.py")], capture_output=True, text=True, errors="replace", env=_test_env(build))
        if done.returncode:
            raise RuntimeError(f"the sample database could not be built: {done.stderr.strip()[-400:]}")
        for rel in ("logs/app.log", "data/collections.db"):
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            _publish(build / rel, src / rel)


def _publish(built: Path, target: Path) -> None:
    """Put a finished file or folder at `target` in one step, unless something is already there."""
    part = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.part")
    try:
        if built.is_dir():
            shutil.copytree(built, part, ignore=COPY_IGNORE)
        else:
            shutil.copy2(built, part)
        try:
            if built.is_dir() or os.name == "nt":
                part.rename(target)      # fails if the target exists (a folder with content on Linux/macOS)
            else:
                os.link(part, target)    # a plain rename would replace an existing file here
        except OSError:
            if not target.exists():      # not a lost race, e.g. a disk without hard links: the content is the same anyway
                os.replace(part, target)
    finally:
        if part.is_dir():
            shutil.rmtree(part, ignore_errors=True)
        else:
            part.unlink(missing_ok=True)


def ensure_prod(reset: bool = False) -> Path:
    ensure_seeded()
    prod = config.settings.prod_sandbox
    if reset and prod.exists():
        shutil.rmtree(prod)
    if not prod.exists():
        prod.parent.mkdir(parents=True, exist_ok=True)
        _publish(config.settings.sandbox_source, prod)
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


def baseline_tests(root: Path | None = None) -> list[str]:
    """The production test files: every candidate must keep them, unchanged and passing."""
    root = root or ensure_prod()
    return sorted(p.relative_to(root).as_posix() for p in (root / "tests").rglob("*.py")) if (root / "tests").is_dir() else []


def workspace_tests(root: Path) -> set[str]:
    """Every Python file under tests/ in a workspace (or production)."""
    return set(baseline_tests(root))


def _closest_text(text: str, wanted: str) -> str:
    """Show the lines of the file that look most like the text that did not match, so the next try can copy them."""
    lines, size = text_lines(text), max(1, len(text_lines(wanted)))
    squeezed = " ".join(wanted.split())
    best, at = 0.0, 0
    for i in range(max(1, len(lines) - size + 1)):
        ratio = difflib.SequenceMatcher(None, " ".join(" ".join(lines[i:i + size]).split()), squeezed, autojunk=False).ratio()
        if ratio > best:
            best, at = ratio, i
    if best < 0.6:
        return " Nothing in the file is close to it: read the file again."
    return (f" The closest text is at line {at + 1}; copy it exactly, including indentation:\n"
            + "\n".join(lines[at:at + min(size, 15)])[:1200])


def _already_done(text: str, replace: str) -> str:
    """The new text is there already, apart from spaces: the edit was made before (for example in the attempt this one builds on)."""
    wanted, have = " ".join(replace.split()), " ".join(text.split())
    return (" The file already contains the new text of this edit, so nothing is left to change here: leave this edit out. If it is the "
            "whole repair, the attempt has it already and its test result does not come from this code.") \
        if len(wanted) >= 20 and wanted in have else ""


def apply_edits(ws: Path, edits: list[dict], new_files: list[dict], own_tests: set[str] = frozenset(),
                known_tests: set[str] = frozenset()) -> list[str]:
    """Apply exact find/replace edits. Each `find` must occur exactly `count` times (default 1); all of them are
    replaced. An explicit count makes repeated code (the same filter in two queries) one unambiguous edit.

    `own_tests` are the test files this case created earlier: the only existing tests that may change.
    Raises integrity.ProtectedFile (a ValueError) for anything a fix may not touch."""
    changed = []
    integrity.check_paths([normalize_rel(e["path"]) for e in edits or []],
                          [normalize_rel(f["path"]) for f in new_files or []],
                          own_tests, set(known_tests) | workspace_tests(ensure_prod()) | workspace_tests(ws))
    for i, e in enumerate(edits or []):
        rel = normalize_rel(e["path"])
        path = safe_path(ws, rel)
        if not path.exists():
            raise ValueError(f"edit {i}: file '{e['path']}' does not exist (use new_files to create files)")
        text = path.read_text(encoding="utf-8")
        want = e.get("count") or 1
        if not isinstance(want, int) or isinstance(want, bool) or want < 1:
            raise ValueError(f"edit {i}: 'count' must be a positive integer")
        n = text.count(e["find"]) if e["find"] else 0
        if n != want:
            hint = (f" If the same text appears {n} times and every occurrence should change, set count={n}."
                    if n > 1 and want == 1 else (not n and _already_done(text, e["replace"])) or _closest_text(text, e["find"]))
            raise ValueError(f"edit {i}: 'find' text must occur exactly {'once' if want == 1 else f'{want} times'} in "
                             f"{e['path']} (found {n}).{hint}")
        path.write_text(text.replace(e["find"], e["replace"]), encoding="utf-8", newline="\n")
        changed.append(rel)
    for f in new_files or []:
        rel = normalize_rel(f["path"])
        path = safe_path(ws, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f["content"], encoding="utf-8", newline="\n")
        changed.append(rel)
    return sorted(set(changed))


def text_lines(text: str, keepends: bool = False) -> list[str]:
    """The lines of a file as the platform counts them everywhere (diffs, reading, searching, edit hints). Only "\\n" ends a
    line; "\\r\\n" counts once and its "\\r" is not shown. str.splitlines() also splits at form feeds, U+2028 and other
    characters, so line numbers from it would not match the diff of the same file. A final line break does not start
    another line, and blank lines in between are kept."""
    parts = re.findall(r"[^\n]*\n|[^\n]+", text)
    return parts if keepends else [p[:-1].removesuffix("\r") if p.endswith("\n") else p for p in parts]


def render_diff(old: str, new: str, before: str, after: str) -> str:
    """A unified diff. A last line without a line break stays on its own line and is marked. Lines are text_lines():
    str.splitlines() would also split at form feeds and other characters, which would put that mark in the middle of a file."""
    lines = difflib.unified_diff(*(text_lines(text, keepends=True) for text in (old, new)), before, after)
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def _earlier_diff(old: str, new: str, before: str, after: str) -> str:
    """The format of repair requests made before the last line was marked. Needed to recognise them, never to show one."""
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), before, after))


def diff_against_prod(ws: Path, changed: list[str], render=render_diff) -> str:
    prod = ensure_prod()
    chunks = []
    for rel in changed:
        old_p, new_p = prod / rel, ws / rel
        old, new = (p.read_text(encoding="utf-8") if p.exists() else "" for p in (old_p, new_p))
        chunks.append(render(old, new, f"a/{rel}", f"b/{rel}"))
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


_trusted = threading.local()


@contextmanager
def trusted_execution():
    """Allow code execution in public mode for the platform's own fixed examples (demo seeding), never for a turn."""
    _trusted.on = True
    try:
        yield
    finally:
        _trusted.on = False


def is_trusted() -> bool:
    """True inside trusted_execution() on this thread (the platform's own fixed example script)."""
    return bool(getattr(_trusted, "on", False))


def _run_isolated(ws: Path, py_args: list[str], timeout_s: int) -> tuple[int | None, str]:
    """Run `python <py_args>` in a workspace the way AI-written code runs here: its own process (group), the scrubbed
    environment, resource limits on Linux/macOS, output capped. Returns (exit code, or None on timeout; output).

    Disabled in public mode: process isolation is not a security boundary strong enough for code written by a model
    that untrusted visitors can steer, so a public deployment runs no such code at all."""
    if config.settings.public_mode and not is_trusted():
        raise PermissionError("code execution is disabled in the public read-only demo")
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


PYTEST_CONFIG = ("pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "tox.ini", "setup.cfg")


def _own_config_only(ws: Path) -> list[str]:
    """Keep a test run inside its workspace. Without this, pytest uses the pytest.ini of any parent folder (the data
    folder normally lies inside this repository) and names the tests relative to it, for example
    'data.workspaces.case-1.attempt-1.tests.test_x'. The same test then has another name in every copy, so the
    comparisons between the copies fail."""
    ws = Path(ws).resolve()
    args = [f"--rootdir={ws}", f"--confcutdir={ws}"]
    if not any((ws / name).exists() for name in PYTEST_CONFIG):
        args += ["-c", os.devnull]
    return args


def run_tests(ws: Path, timeout_s: int | None = None, tests: list[str] | None = None) -> tuple[str, str, dict]:
    """Run the service test suite (or only `tests`) in a directory. Returns (status, output, per-test results)."""
    return run_tests_detailed(ws, timeout_s, tests)[:3]


def run_tests_detailed(ws: Path, timeout_s: int | None = None,
                       tests: list[str] | None = None) -> tuple[str, str, dict, dict]:
    """run_tests plus a fourth value: pytest's failure text per failing test (used to find out what raised it).

    Per-test results come from pytest's JUnit report: {test id: 'passed' | 'failed' | 'crashed' | 'error' | 'skipped'}.
    'failed' = an assertion failed; 'crashed' = the test body raised some other exception (for example it called a
    function that does not exist); 'error' = it could not even run (import error, broken fixture)."""
    timeout_s = timeout_s or config.settings.test_timeout_s
    report = Path(tempfile.mkdtemp(prefix="junit-")) / "report.xml"
    try:
        args = ["-m", "pytest", "-q", "-rf", "--no-header", "-p", "no:cacheprovider", f"--junitxml={report}",
                *_own_config_only(ws)]
        code, out = _run_isolated(ws, args + list(tests or []), timeout_s)
        results, details = _junit_results(report)
    finally:
        shutil.rmtree(report.parent, ignore_errors=True)
    if code is None:
        return "error", f"test run timed out after {timeout_s}s (the test processes were stopped)", results, details
    return {0: "passed", 1: "failed"}.get(code, "error"), out, results, details


def _junit_results(report: Path) -> tuple[dict[str, str], dict[str, str]]:
    import xml.etree.ElementTree as ET
    if not report.exists():
        return {}, {}
    try:
        root = ET.parse(report).getroot()
    except ET.ParseError:
        return {}, {}
    out, details = {}, {}
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        tags = {child.tag: child for child in case}
        problem = tags.get("error", tags.get("failure"))
        if problem is not None:
            details[name] = f"{problem.text or ''}\n{problem.get('message') or ''}"[-4000:]
        if "error" in tags:
            out[name] = "error"
        elif "failure" in tags:
            message = (tags["failure"].get("message") or "").lstrip()
            out[name] = "failed" if message.startswith(("assert", "AssertionError")) else "crashed"
        else:
            out[name] = "skipped" if "skipped" in tags else "passed"
    return out, details


_baseline_ids: dict[str, set[str]] = {}


def baseline_test_ids(key: str, timeout_s: int | None = None) -> set[str]:
    """The ids of the tests that pass on unchanged production code. `key` fingerprints that code, so the suite runs
    once per version. Every one of them must be present and passing for a candidate: counting only the failures
    would miss tests that silently disappeared from the run."""
    if key not in _baseline_ids:
        with tempfile.TemporaryDirectory(prefix="baseline-", ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp) / "original"
            shutil.copytree(ensure_prod(), copy, ignore=shutil.ignore_patterns(
                "__pycache__", ".pytest_cache", "*.pyc", "data", "logs"))
            _, _, results = run_tests(copy, timeout_s, tests=baseline_tests_only())
        _baseline_ids[key] = {t for t, r in results.items() if r == "passed"}
    return _baseline_ids[key]


def baseline_tests_only() -> list[str]:
    return [t for t in baseline_tests() if posixpath.basename(t).startswith("test_")]


def without_the_repair(ws: Path, test_files: list[str]) -> dict[str, str]:
    """The results of these test files on the unchanged production code. Says whether a failure has anything to do with a repair."""
    with tempfile.TemporaryDirectory(prefix="unchanged-", ignore_cleanup_errors=True) as tmp:
        copy = Path(tmp) / "original"
        shutil.copytree(ensure_prod(), copy, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", "data", "logs"))
        for rel in test_files:
            dst = safe_path(copy, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(safe_path(ws, rel), dst)
        return run_tests(copy, tests=test_files)[2]


def regression_check(ws: Path, test_files: list[str], timeout_s: int | None = None) -> dict:
    """Does the attempt's new test prove the bug? Run it against the ORIGINAL production code: at least one test
    must fail an assertion there (an import error or a broken fixture proves nothing). The candidate side is covered
    by the full suite passing."""
    if not test_files:
        return {"status": "missing", "detail": "the attempt adds no test file under tests/"}
    tmp = Path(tempfile.mkdtemp(prefix="regression-", dir=ws.parent))
    try:
        shutil.copytree(ensure_prod(), tmp / "original", ignore=shutil.ignore_patterns(
            "__pycache__", ".pytest_cache", "*.pyc", "data", "logs"))
        for rel in test_files:
            dst = safe_path(tmp / "original", rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(safe_path(ws, rel), dst)
        status, out, results = run_tests(tmp / "original", timeout_s, tests=test_files)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    failed = sorted(t for t, r in results.items() if r == "failed")
    errored = sorted(t for t, r in results.items() if r in ("error", "crashed"))
    if failed:
        return {"status": "proven", "detail": f"{len(failed)} new test(s) fail an assertion on the original code and "
                                              f"pass on the candidate", "failing_on_original": failed[:50]}
    if errored or status == "error":
        return {"status": "invalid", "detail": "the new test could not run on the original code (import error, broken "
                                               "fixture or an exception other than a failed assertion), so it proves "
                                               "nothing", "output": knowledge.ending(out, 800)}
    return {"status": "not_failing", "detail": "the new test also passes on the original code, so it does not "
                                               "reproduce the bug"}


# How long code may take to answer. Every request starts its own Python process, and on a busy computer the start alone can take
# longer than half a minute. A single request and a batch (verification.run_batch) have the same limit for that reason.
ANSWER_TIMEOUT_S = 90


class PreviewError(Exception):
    """A fix attempt's code could not serve the request (it crashed, timed out or printed no result)."""


class PreviewTimeout(PreviewError):
    """No answer in time. That says something about the code or about a busy computer, and nobody can tell which."""


def preview_api(ws: Path, path: str, params: dict, timeout_s: int = ANSWER_TIMEOUT_S) -> dict:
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
        log.warning("no answer from %s within %ss (%s)", path, timeout_s, ws)
        raise PreviewTimeout(f"no answer within {timeout_s}s. Either the code hangs, or this computer is overloaded: a timeout alone is no evidence "
                             f"about the code, so try once more before you conclude anything")
    for line in reversed(out.splitlines()):
        if line.startswith("__PREVIEW__ "):
            return json.loads(line[len("__PREVIEW__ "):])
    raise PreviewError(f"the code failed on this request:\n{knowledge.ending(out, 1500)}")


class MergeError(Exception):
    """A pull request cannot be merged as it stands (its workspace is gone, or production changed under it)."""


def check_mergeable(ws: Path, changed: list[str], reviewed_diff: str) -> None:
    """Optimistic concurrency for merges: the change a reviewer approved must still be the change that lands.

    Merging copies whole files, so if another PR changed the same file after this attempt was prepared, copying
    would silently revert that change. Recomputing the diff against current production detects it."""
    if not ws.is_dir():
        raise MergeError("the fix attempt's workspace no longer exists (was the sample service reset?). Reject this "
                         "pull request and ask the agent to prepare the fix again.")
    if reviewed_diff not in (diff_against_prod(ws, changed), diff_against_prod(ws, changed, _earlier_diff)):
        raise MergeError("production changed since this pull request was prepared (another change touched the same "
                         "files). Merging would overwrite that change. Reject it and ask the agent to rebuild the fix "
                         "on the current code.")


def _put(dst: Path, data: bytes) -> None:
    """Replace one file in a single step: a stop at any moment leaves its old or its new content, never a part of it."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    try:
        with open(part, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, dst)
    finally:
        part.unlink(missing_ok=True)
    if os.name != "nt":  # the new name has to survive a power cut too
        folder = os.open(dst.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _text(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def plan_deployment(ws: Path, changed: list[str]) -> list[dict]:
    """What a deployment will do: every file with its content before (None: it does not exist yet) and after. All files
    are read before the first one is written, so a missing one cannot leave half a repair behind. The contents are
    base64 text: delivery.py stores the plan, and with it either version can be recognised and restored later."""
    prod, out = ensure_prod(), []
    for rel in map(normalize_rel, changed):
        src, dst = safe_path(ws, rel), safe_path(prod, rel)
        out.append({"path": rel, "before": _text(dst.read_bytes()) if dst.exists() else None, "after": _text(src.read_bytes())})
    return out


def file_version(f: dict) -> str:
    """Which version of a planned file production has now: 'before', 'after', 'other' (somebody else changed it) or
    'unreadable'. A plan without 'before' does not know what the file was."""
    try:
        now = _text(safe_path(ensure_prod(), f["path"]).read_bytes())
    except FileNotFoundError:
        now = None
    except OSError:
        return "unreadable"
    return "after" if now == f["after"] else "before" if "before" in f and now == f["before"] else "other"


def deployment_state(files: list[dict]) -> str:
    """'before' or 'after': production has one complete version. 'mixed': a part of each, and the plan can undo it.
    'unknown': it cannot be proven what belongs there."""
    versions = [(f, file_version(f)) for f in files]
    kinds = {v for f, v in versions if v not in ("before", "after") or f.get("before", "") != f["after"]}
    if not files or kinds - {"before", "after"}:
        return "unknown"
    if len(kinds) < 2:
        return "before" if kinds == {"before"} else "after"
    return "mixed" if all("before" in f for f, v in versions if v == "after") else "unknown"


def undo_deployment(files: list[dict]) -> None:
    """Put back what production had before. Only a file that has exactly the new content is touched, so a change by
    somebody else is never overwritten. Can be repeated. Raises OSError with the files that could not be put back."""
    prod, stuck = ensure_prod(), []
    for f in reversed(files):
        dst = safe_path(prod, f["path"])
        try:
            dst.with_name(dst.name + ".part").unlink(missing_ok=True)  # a stop can leave this half-written copy behind
            if f.get("before", f["after"]) == f["after"] or file_version(f) != "after":
                continue
            if f["before"] is None:
                dst.unlink()
                continue
            try:
                _put(dst, base64.b64decode(f["before"]))
            except Exception:  # e.g. Windows does not replace a file that is open, but lets it be written
                dst.write_bytes(base64.b64decode(f["before"]))
        except Exception as e:
            stuck.append(f"{f['path']}: {e}")
    if stuck:
        raise OSError("could not put back " + "; ".join(stuck))


def merge_to_prod(ws: Path, changed: list[str]) -> None:
    """Deploy files changed in a workspace to prod: all of them, or none. Called only after a human approves a PR.

    After an error the old files are put back. Whether that worked, or the process stopped in between, is for
    delivery.py to find out: it stored the plan before this call and compares production with it."""
    prod, files = ensure_prod(), plan_deployment(ws, changed)
    try:
        for f in files:
            _put(safe_path(prod, f["path"]), base64.b64decode(f["after"]))
    except BaseException:
        with suppress(OSError):
            undo_deployment(files)
        raise


# ----------------------------------------------------------------- service API

def service_get(path: str, params: dict) -> dict:
    """One GET against the production service. Like previews, it runs in the isolated subprocess on a copy of the
    data: service code is code merged from AI-written fixes, so it never runs inside the server process, which holds
    the model API key."""
    return preview_api(ensure_prod(), path, params)
