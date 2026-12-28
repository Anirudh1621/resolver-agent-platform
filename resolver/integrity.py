"""Rules that keep the evidence of a repair honest: which files a fix may touch, and why a test run failed.

Two questions are answered here, both without trusting the model:

  * May this fix change this file? Only service code (collections_app/) and test files the case itself created.
    Every other test is protected: the ones that ship with the service AND any that appeared later, for example a
    failing test added by another team while the agent was working.
  * Was a failed run the fault of the agent's own new test, or of the code? A test that never ran because of a typo
    says nothing about the repair, so it may be corrected without using up an attempt (a bounded number of times).
    A failed assertion or an error inside the service is a real result and never qualifies. The corrected test must
    still check exactly the same thing (`correction_problems`).
"""
import ast
import builtins
import copy
import difflib
import posixpath
import re

# Files that decide which tests run and how. Changing one could make a failing suite look green.
TEST_CONFIG_FILES = {"conftest.py", "pytest.ini", ".pytest.ini", "setup.cfg", "pyproject.toml", "tox.ini",
                     "sitecustomize.py", "usercustomize.py"}
_TEST_NAME = re.compile(r"^tests/(?:[\w-]+/)*test_[\w-]+\.py$")
_SKIP_NAMES = {"skip", "skipif", "xfail", "importorskip", "skipTest"}

# Errors that mean "this test is written wrongly" when they are raised by the test file itself.
AUTHORING_ERRORS = {"SyntaxError", "IndentationError", "TabError", "NameError", "UnboundLocalError", "ImportError",
                    "ModuleNotFoundError", "OperationalError", "ProgrammingError", "IntegrityError", "InterfaceError"}
_WRONG_CALL = re.compile(r"TypeError: .*(missing \d+ required|unexpected keyword argument|takes (from )?\d+|"
                         r"takes no (keyword )?arguments)|AttributeError: module ")


class ProtectedFile(ValueError):
    """A fix tried to change a file it may not touch. Recorded in the audit log and shown to reviewers."""


def check_paths(edited: list[str], created: list[str], own_tests: set[str], known_tests: set[str]) -> None:
    """Refuse changes to protected files. Paths are canonical (sandbox.normalize_rel) and compared without case,
    because Tests/Test_Dashboard.py is the same file as tests/test_dashboard.py on Windows and macOS.

    own_tests: test files this case created earlier. known_tests: every test file that exists for this case."""
    own = {t.lower() for t in own_tests}
    known = {t.lower() for t in known_tests}
    for rel in [*edited, *created]:
        low = rel.lower()
        if posixpath.basename(low) in TEST_CONFIG_FILES:
            raise ProtectedFile(f"'{rel}' configures how tests run and cannot be created or changed by a fix attempt")
        if low in known and low not in own:
            raise ProtectedFile(f"'{rel}' is an existing test that this case did not create. The baseline test suite must "
                                f"stay unchanged: never edit, replace or disable a test to make it pass. If it fails, "
                                f"explain why; add your own test in a new file under tests/")
        if low.startswith("tests/"):
            if not _TEST_NAME.match(rel):
                raise ProtectedFile(f"'{rel}': a fix may only add test files named tests/test_<something>.py")
        elif not (low.startswith("collections_app/") and low.endswith(".py")):
            raise ProtectedFile(f"'{rel}' is outside the service code: a fix may only change collections_app/*.py and add "
                                f"new files under tests/")


def test_problems(source: str) -> list[str]:
    """Reasons a new test file is not acceptable at all: it can switch itself off. (A file with a syntax error is
    left to the test run, which reports it.)"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found = set()
    for node in ast.walk(tree):
        name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
        if name in _SKIP_NAMES:
            found.add(f"it can skip itself or expect failure ('{name}')")
        elif name == "_exit" or (isinstance(node, ast.Attribute) and name == "exit"
                                 and isinstance(node.value, ast.Name) and node.value.id in ("sys", "os", "pytest")):
            found.add("it can stop the test run early")
    return sorted(found)


def test_warnings(source: str) -> list[str]:
    """Weaknesses worth telling the author and the reviewer about. They do not block: such a test simply cannot
    prove anything, because it also passes on the original code."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("test")]:
        asserts = [n for n in ast.walk(fn) if isinstance(n, ast.Assert)]
        raises = any(isinstance(n, ast.Attribute) and n.attr == "raises" for n in ast.walk(fn))
        meaningful = [a for a in asserts if any(isinstance(n, (ast.Name, ast.Call, ast.Attribute)) for n in ast.walk(a.test))]
        if not meaningful and not raises:
            out.append(f"{fn.name} asserts nothing about the service" + (" (constant assertion)" if asserts else ""))
    if "collections_app" not in source:
        out.append("the file never uses the service (no import from collections_app)")
    return out


test_problems.__test__ = test_warnings.__test__ = False  # not pytest tests, in case a test module imports them


# ------------------------------------------------------------------ correcting a test without changing what it checks

_FAKES = {"mock", "patch", "MagicMock", "Mock", "AsyncMock", "ANY", "monkeypatch", "setattr", "delattr", "exec", "eval", "compile", "globals", "locals",
          "vars", "builtins", "importlib", "__import__", "modules", "suppress", "__test__", "atexit", "settrace"}


def correction_problems(before: str, after: str, detail: str = "") -> list[str]:
    """Why `after` may not replace `before` as a correction of a test that could not run.

    A correction may repair how the test gets to its checks: imports, fixtures, inserted rows, a misspelt name, missing
    call arguments. It may not change the checks. Each check is compared as parsed code TOGETHER with the values that
    flow into it, so neither `assert True`, nor another expected value, nor `result = {"total": 1500}` in front of an
    untouched assertion gets through. If the old file cannot be parsed, its words must stay the same and only brackets,
    quotes, colons, indentation and imports may differ. What cannot be shown to be the same is refused: a new repair
    attempt can still bring a different test. `detail` is the recorded reason why the test could not run."""
    new = _Module(ast.parse(after))
    try:
        old = _Module(ast.parse(before))
    except (SyntaxError, ValueError):
        return _same_words(before, after)
    lost = sorted(set(old.tests) - set(new.tests))
    if lost:
        return [f"it removes the test {', '.join(lost)}"]
    if new.repeated - old.repeated:
        return [f"it defines {', '.join(sorted(new.repeated - old.repeated))} twice, so the first one never runs"]
    out = _new_tricks(old, new)
    for name, fn in old.tests.items():
        out += [f"{name}: {p}" for p in _test_changed(old, new, fn, new.tests[name], detail)]
    for name, fn in old.helpers.items():  # a helper that holds assertions is part of the test
        if _has_checks(fn) and (name not in new.helpers or ast.dump(fn) != ast.dump(new.helpers[name])):
            out.append(f"the checking function {name} changed")
    return out


def _is_fixture(fn: ast.AST) -> bool:
    return any("fixture" in ast.dump(d) for d in fn.decorator_list)


def _root(node: ast.AST) -> str | None:
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call, ast.Starred)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _has_checks(fn: ast.AST) -> bool:
    return any(isinstance(n, ast.Assert) or isinstance(n, ast.Attribute) and (n.attr == "raises" or n.attr.startswith("assert")) for n in ast.walk(fn))


class _Module:
    """A test file, reduced to what matters here: its tests, helpers, fixtures, imports and module-level values."""

    def __init__(self, tree: ast.Module):
        self.tree, self.tests, self.helpers, self.fixtures = tree, {}, {}, {}
        self.imports: dict[str, tuple[str, str]] = {}
        self.repeated: set[str] = set()
        self.other: list[ast.stmt] = []
        self._read(tree.body, "")
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                self.imports.update({(a.asname or a.name.split(".")[0]): (a.name, "") for a in n.names})
            elif isinstance(n, ast.ImportFrom):
                self.imports.update({(a.asname or a.name): (n.module or "", a.name) for a in n.names})

    def _read(self, body, prefix):
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                group = self.tests if n.name.startswith("test") else self.fixtures if _is_fixture(n) else self.helpers
                if any(prefix + n.name in g for g in (self.tests, self.fixtures, self.helpers)):
                    self.repeated.add(prefix + n.name)
                group[prefix + n.name] = n
            elif isinstance(n, ast.ClassDef):
                self._read(n.body, f"{prefix}{n.name}.")
                self.other.append(ast.ClassDef(name=n.name, bases=n.bases, keywords=n.keywords, decorator_list=n.decorator_list, type_params=[],
                                               body=[b for b in n.body if not isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef))] or [ast.Pass()]))
            elif not isinstance(n, (ast.Import, ast.ImportFrom)):
                self.other.append(n)

    def service_names(self) -> set[str]:
        return {n for n, (module, _) in self.imports.items() if module.split(".")[0] == "collections_app"}


def _new_tricks(old: _Module, new: _Module) -> list[str]:
    def used(m):
        words = {n.id if isinstance(n, ast.Name) else n.attr for n in ast.walk(m.tree) if isinstance(n, (ast.Name, ast.Attribute))}
        words |= {w for n in ast.walk(m.tree) if isinstance(n, (ast.FunctionDef, ast.Lambda)) for w in [a.arg for a in n.args.args]}
        return words | {p for pair in m.imports.values() for p in pair[0].split(".") + [pair[1]]} | set(m.imports)
    out = [f"it adds '{w}', which can replace the code under test" for w in sorted((used(new) - used(old)) & _FAKES)]
    had = {ast.dump(n) for n in old.other}
    for n in new.other:
        if ast.dump(n) not in had and not (isinstance(n, ast.Assign) and all(isinstance(t, ast.Name) and not t.id.startswith(("test", "__")) for t in n.targets)):
            out.append("it adds a statement outside the tests that is neither an import, a constant nor a fixture")
    for n in ast.walk(new.tree):  # dashboard.collection_summary = lambda *a: {...}
        targets = n.targets if isinstance(n, (ast.Assign, ast.Delete)) else [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else []
        if any(isinstance(t, (ast.Attribute, ast.Subscript)) and _root(t) in new.service_names() for t in targets):
            out.append("it replaces part of the service")
    for name, (module, attr) in new.imports.items():
        was = old.imports.get(name)
        if was and was[0].split(".")[0] == "collections_app" and (module.split(".")[0] != "collections_app" or attr != was[1]):
            out.append(f"'{name}' no longer comes from the service")
    return out


class _Checks:
    """The checks of one test, in order, with the surrounding control flow and every value that flows into them."""

    def __init__(self, module: _Module, fn: ast.FunctionDef):
        self.m, self.fn = module, fn
        a = fn.args
        self.params = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
        self.defaults = len(a.defaults) + len([d for d in a.kw_defaults if d])
        self.defs: dict[str, list[tuple[int, ast.expr]]] = {}
        for scope in (module.other, fn.body):
            for stmt in scope:
                for n in ast.walk(stmt):
                    self._define(n)
        self.checks: list[tuple[tuple, ast.stmt]] = []
        self._collect(fn.body, ())

    def _add(self, name: str, line: int, kind: str, *parts: ast.expr) -> None:
        self.defs.setdefault(name, []).append((line, parts[0] if kind == "=" else ast.Call(func=ast.Name(id=f"<{kind}>", ctx=ast.Load()),
                                                                                          args=list(parts), keywords=[])))

    def _define(self, n: ast.AST) -> None:
        def bind(target, value, kind="="):
            if isinstance(target, ast.Name):
                self._add(target.id, n.lineno, kind, value)
            elif isinstance(target, (ast.Tuple, ast.List)):
                for i, t in enumerate(target.elts):
                    bind(t, value, f"item {i} of {kind}")
            elif (root := _root(target)) and root not in self.m.imports:
                self._add(root, n.lineno, "change", ast.Constant(ast.dump(target)), value)
        if isinstance(n, ast.Assign):
            for t in n.targets:
                bind(t, n.value)
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
            bind(n.target, n.value)
        elif isinstance(n, ast.AugAssign):
            bind(n.target, n.value, f"aug {type(n.op).__name__}")
        elif isinstance(n, (ast.For, ast.AsyncFor)):
            bind(n.target, n.iter, "each")
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for i in n.items:
                if i.optional_vars is not None:
                    bind(i.optional_vars, i.context_expr, "with")
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute):
            root = _root(n.value.func)                                          # rows.append(...), result.update(...)
            if root and root not in self.m.imports and not n.value.func.attr.startswith(("execute", "commit")):  # inserted rows are setup
                self._add(root, n.lineno, "call", n.value)

    def _collect(self, body: list[ast.stmt], around: tuple) -> None:
        for n in body:
            if isinstance(n, ast.Assert) or self._is_checking_call(n):
                self.checks.append((around, n))
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                if any(isinstance(x, ast.Attribute) and x.attr in ("raises", "warns") for i in n.items for x in ast.walk(i.context_expr)):
                    self.checks.append((around, n))
                self._collect(n.body, around + ("with " + ";".join(ast.dump(i.context_expr) for i in n.items),))
            elif isinstance(n, (ast.If, ast.While)):
                self._collect(n.body, around + (f"{type(n).__name__} {ast.dump(n.test)}",))
                self._collect(n.orelse, around + (f"else {ast.dump(n.test)}",))
            elif isinstance(n, (ast.For, ast.AsyncFor)):
                self._collect(n.body, around + (f"for {self.expanded(n.iter, n.lineno)}",))
                self._collect(n.orelse, around + ("for-else",))
            elif isinstance(n, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                kept = "try " + ";".join(ast.dump(h) for h in n.handlers)
                self._collect(n.body, around + (kept,))
                for h in n.handlers:
                    self._collect(h.body, around + ("handler",))
                self._collect(n.orelse + n.finalbody, around + ("try-else",))
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._collect(n.body, around + (f"inner {n.name}",))

    def _is_checking_call(self, n: ast.stmt) -> bool:
        if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)):
            return False
        f = n.value.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        return name.startswith("assert") or name in self.m.helpers and _has_checks(self.m.helpers[name])

    def values(self, name: str, line: int) -> list[ast.expr]:
        return [v for at, v in self.defs.get(name, []) if at < line]

    def expanded(self, node: ast.AST, line: int, keep: frozenset = frozenset(), depth: int = 0) -> str:
        """The code of `node` with every local name replaced by what was assigned to it."""
        me = self

        class Inline(ast.NodeTransformer):
            def visit_Name(self, n):
                known = me.values(n.id, line)
                if n.id in keep or n.id in me.params and not known or not known or depth > 6:
                    return ast.Name(id=n.id, ctx=ast.Load())
                return ast.Constant(f"<{n.id} := " + " | ".join(me.expanded(v, line, keep | {n.id}, depth + 1) for v in known) + ">")
        return ast.dump(Inline().visit(copy.deepcopy(node)))

    def reach(self, name: str, line: int, seen: frozenset = frozenset()) -> set[str]:
        """Every name that `name` depends on, itself included."""
        out = {name}
        for v in self.values(name, line):
            for n in _names(v) - seen - {name}:
                out |= self.reach(n, line, seen | {name})
        return out

    def content(self, check: ast.stmt) -> ast.AST:
        return check.test if isinstance(check, ast.Assert) else check  # the message of an assertion may change

    def bound(self, name: str, line: int) -> str:
        if self.values(name, line):
            return "value"
        if name in self.params:
            return "parameter"
        if name in self.m.imports:
            return "import"
        if name in self.m.helpers:
            return "function"
        return "builtin" if name in dir(builtins) else ""


def _test_changed(old: _Module, new: _Module, f_old: ast.FunctionDef, f_new: ast.FunctionDef, detail: str) -> list[str]:
    a, b = _Checks(old, f_old), _Checks(new, f_new)
    if [ast.dump(d) for d in f_old.decorator_list] != [ast.dump(d) for d in f_new.decorator_list]:
        return ["its decorators changed (they decide which cases run)"]
    if b.defaults > a.defaults:
        return ["a test argument got a default value"]
    exits = (ast.Return, ast.Raise, ast.Break, ast.Continue, ast.Yield)
    if sum(isinstance(n, exits) for n in ast.walk(f_new)) > sum(isinstance(n, exits) for n in ast.walk(f_old)):
        return ["it can now end before its checks"]
    if len(b.checks) < len(a.checks):
        return ["it has fewer checks than before"]
    typo = re.search(r"name '(\w+)' is not defined", detail or "")
    wrong_call = bool(_WRONG_CALL.search(detail or ""))
    at, out = 0, []
    for around, check in a.checks:
        for j in range(at, len(b.checks)):
            problem = _check_changed(a, b, (around, check), b.checks[j], typo.group(1) if typo else None, wrong_call)
            if not problem:
                at = j + 1
                break
            if j == at:
                first = problem
        else:
            what = ast.unparse(a.content(check)).split("\n")[0][:120]
            return out + [f"the check `{what}` is no longer the same ({first if at < len(b.checks) else 'it is missing'})"]
    return out


def _check_changed(a: _Checks, b: _Checks, was: tuple, now: tuple, missing: str | None, wrong_call: bool) -> str:
    """'' when `now` still checks what `was` checked."""
    (around_a, x), (around_b, y) = was, now
    if around_a != around_b:
        return "it now runs under a different condition"
    ex, ey = a.content(x), b.content(y)
    names = {n for name in _names(ex) for n in a.reach(name, x.lineno)}
    unknown = {n for n in names if not a.bound(n, x.lineno)}          # what made the old test crash
    if missing and missing in unknown and missing not in _names(b.fn):
        like = [n for n in sorted(_names(ey) | {n for name in _names(ey) for n in b.reach(name, y.lineno)})
                if n not in names - {missing} or n in _names(ey)]
        for n in like:                                                  # a misspelt name: the same check with the right one
            if n != missing and difflib.SequenceMatcher(None, n, missing).ratio() >= 0.75:
                fixed = copy.deepcopy(a.m.tree)
                for node in ast.walk(fixed):
                    if isinstance(node, ast.Name) and node.id == missing:
                        node.id = n
                m = _Module(fixed)
                twin = next((f for f in m.tests.values() if f.name == a.fn.name and f.lineno == a.fn.lineno), None)
                if twin:
                    c = _Checks(m, twin)
                    same = [k for k in c.checks if k[1].lineno == x.lineno]
                    return _check_changed(c, b, same[0], now, None, wrong_call) if same else "a name changed"
    keep = frozenset(unknown)
    if a.expanded(ex, x.lineno, keep) != b.expanded(ey, y.lineno, keep):
        if not (wrong_call and _more_arguments(a, b, ex, ey, x.lineno, y.lineno, keep)):
            return "the comparison or a value that flows into it is different"
    for n in sorted(names - unknown):
        if a.bound(n, x.lineno) != b.bound(n, y.lineno):
            return f"'{n}' now means something else"
    service = b.m.service_names()
    for n in sorted(unknown):
        kind = b.bound(n, y.lineno)
        if kind == "value" and not (b.reach(n, y.lineno) & service):
            return f"'{n}' was undefined and is now a value that does not come from the service"
        if kind == "function":
            return f"'{n}' is now defined by the test itself"
    for n in sorted(names | unknown):
        if n in b.m.fixtures and b.bound(n, y.lineno) == "parameter" and _plain_operand(ey, n):
            if n not in a.m.fixtures or ast.dump(a.m.fixtures[n]) != ast.dump(b.m.fixtures[n]):
                return f"the value '{n}' is now supplied by a changed fixture"
    if names and unknown and not any(b.reach(n, y.lineno) & (service | b.params) for n in names):
        return "it no longer looks at the service"
    return ""


def _plain_operand(expr: ast.AST, name: str) -> bool:
    """Is the name compared itself, rather than handed to a call or used as `name.method()`?"""
    inside = {id(x) for c in ast.walk(expr) if isinstance(c, ast.Call) for part in [*c.args, *[k.value for k in c.keywords], c.func] for x in ast.walk(part)}
    return any(isinstance(n, ast.Name) and n.id == name and id(n) not in inside for n in ast.walk(expr))


def _more_arguments(a: _Checks, b: _Checks, x, y, line_a: int, line_b: int, keep: frozenset) -> bool:
    """Same code, except that a call which was missing arguments received them; every argument it had is still there."""
    def values(checks, n, line):
        return checks.values(n.id, line) if isinstance(n, ast.Name) and n.id not in keep else []

    def same(p, q, depth=0):
        if depth > 40:
            return False
        if isinstance(p, ast.Name) and isinstance(q, ast.Name) and (vp := values(a, p, line_a)):
            vq = values(b, q, line_b)
            return p.id == q.id and len(vp) == len(vq) and all(same(i, j, depth + 1) for i, j in zip(vp, vq))
        if type(p) is not type(q):
            return False
        if isinstance(p, ast.Call):
            mine, theirs = [*p.args, *[k.value for k in p.keywords]], [*q.args, *[k.value for k in q.keywords]]
            for arg in mine:
                hit = next((t for t in theirs if same(arg, t, depth + 1)), None)
                if hit is None:
                    return False
                theirs.remove(hit)
            service_call = _root(q.func) in b.m.service_names()
            return same(p.func, q.func, depth + 1) and (not theirs or service_call)
        for field, value in ast.iter_fields(p):
            other = getattr(q, field, None)
            if isinstance(value, ast.AST):
                if not isinstance(other, ast.AST) or not same(value, other, depth + 1):
                    return False
            elif isinstance(value, list):
                if len(value) != len(other or []) or not all(same(i, j, depth + 1) if isinstance(i, ast.AST) else i == j for i, j in zip(value, other)):
                    return False
            elif value != other:
                return False
        return True
    return same(x, y)


def _same_words(before: str, after: str) -> list[str]:
    """For a file that never parsed: every word, number and operator must still be there, in the same order. Only brackets,
    quotes, commas, colons, comments, indentation and '=' versus '==' may differ, and imports may be added or repaired."""
    def words(text):
        lines = [re.sub(r"(^|\s)#.*$", "", ln) for ln in text.splitlines() if not re.match(r"\s*(from\s+\S+\s+import|import\s)\b", ln)]
        return [w.replace("==", "=") for w in re.findall(r"\w+|[<>!=+*/%&|^~@-]+", "\n".join(lines))]
    a, b = words(before), words(after)
    if a == b:
        return []
    diff = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return [f"the old file could not be parsed, so its words have to stay the same: '{' '.join(a[diff:diff + 4])}' became '{' '.join(b[diff:diff + 4])}'"]


def classify_failure(status: str, output: str, results: dict[str, str], details: dict[str, str], own_tests: set[str],
                     others_pass: bool) -> dict:
    """Why did a test run not pass? Returns {kind, detail, correctable, file}.

    kinds: timeout, existing_test, assertion, service_error, test_authoring, unknown. Only 'test_authoring' can be
    corrected without a new attempt, and only when every other test passes and the error was raised by the agent's
    own new test file, not by the code it calls."""
    def out(kind, detail, correctable=False, file=None):
        return {"kind": kind, "detail": detail[:400], "correctable": correctable, "file": file}

    if "timed out" in output[:200]:
        return out("timeout", "the test run did not finish in time")
    if not others_pass:
        return out("existing_test", "a test that this case did not create fails")
    own_modules = {t[:-3].replace("/", "."): t for t in own_tests}
    bad = {t: r for t, r in results.items() if r not in ("passed", "skipped")}
    if not bad:
        return out("unknown", "the run failed without a failing test")
    files = set()
    for test, result in bad.items():
        text = details.get(test, "")
        file = _file_of(test, own_modules)
        if result == "failed":
            return out("assertion", f"{test}: an assertion failed")
        if file is None:
            return out("existing_test", f"{test} is not a test this case created")
        where, error = _raised_at(text)
        name = error.split(":")[0].split(".")[-1]
        authoring = name in AUTHORING_ERRORS or bool(_WRONG_CALL.search(error)) or "fixture '" in text
        if not authoring:
            return out("service_error" if where and where.startswith("collections_app/") else "unknown",
                       f"{test}: {error or 'no error found'}")
        if where and not where.endswith(posixpath.basename(file)) and "conftest" not in where and name not in (
                "SyntaxError", "IndentationError", "TabError"):
            return out("service_error", f"{test}: {error} (raised in {where})")
        files.add(file)
    if len(files) != 1:
        return out("test_authoring", f"errors in {len(files)} of the new test files: correct them in a new attempt")
    first = next(iter(bad))
    return out("test_authoring", f"the new test could not run: {_raised_at(details.get(first, ''))[1] or 'error at setup'}",
               True, files.pop())


def uses_the_service(source: str) -> bool:
    """Can this test file reach the service's code at all? False only if it plainly cannot: no import of it, no fixtures, nothing that
    loads or runs something else."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return True
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or "."] if isinstance(node, ast.ImportFrom) else []
        if any(n.split(".")[0] not in ("pytest", "math", "decimal", "datetime", "re", "json") for n in names):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (node.args.args or node.args.kwonlyargs):
            return True
        if isinstance(node, ast.Name) and node.id in ("__import__", "exec", "eval", "open", "globals"):
            return True
    return False


def explain_existing(failing: list[str], unchanged: dict[str, str], files: dict[str, str]) -> dict:
    """Existing tests fail with the repair. Do they fail without it, too? Measured on the unchanged code, so nobody has to guess.
    `unchanged`: their results there. `files`: the source of the test files."""
    names = ", ".join(sorted(files)) or "an existing test"
    known = [unchanged[t] for t in failing if t in unchanged]
    if not known or len(known) < len(failing):
        return {"unrelated": None, "detail": f"a test that this case did not create fails ({names}). Its cause is not known"}
    if all(r != "passed" for r in known):
        return {"unrelated": True, "detail": f"a test that this case did not create fails ({names}). It fails in the same way without the repair, so "
                                             f"the repair is not the cause" + ("" if any(uses_the_service(s) for s in files.values()) else
                                                                               ". It uses no code of the service, so no repair can make it pass")}
    return {"unrelated": False, "detail": f"a test that this case did not create fails ({names}). It passes without the repair, so the repair causes it"}


def _file_of(test_id: str, own_modules: dict[str, str]) -> str | None:
    """JUnit ids look like 'tests.test_x::test_name', or '::tests.test_x' when the file could not be imported."""
    left, _, right = test_id.partition("::")
    return own_modules.get(left) or own_modules.get(right)


_LAST_FRAME = re.compile(r"^(?:E\s+)?(?:File \")?([\w./\\-]+\.py)(?:\", line |:)(\d+)(?:: (\w[\w.]*))?", re.M)
_ERROR_LINE = re.compile(r"^E\s+([\w.]*(?:Error|Exception)\b[^\n]*)", re.M)


def _raised_at(text: str) -> tuple[str | None, str]:
    """(file that raised, 'ErrorType: message') from pytest's own failure text."""
    frames = [m.group(1).replace("\\", "/") for m in _LAST_FRAME.finditer(text)]
    where = next((re.sub(r"^.*?((?:tests|collections_app)/)", r"\1", f) for f in reversed(frames)
                  if "tests/" in f or "collections_app/" in f), None)
    errors = _ERROR_LINE.findall(text)
    return where, errors[-1].strip() if errors else ""
