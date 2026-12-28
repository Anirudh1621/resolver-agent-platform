"""Score finished evaluation runs again with scoring v3. Reads saved evidence only: no model, no network, no writes to
the runs (the databases are opened read-only).

    python -m evals.rescore path/to/runs [--out comparison.md] [--json comparison.json]

`path/to/runs` is searched for every `resolver.db` file (each in its own evidence folder). The scenario id
comes from the folder name (eval-<scenario id>-<random>). The v2 checks, which v3 keeps, come from the run's own record:

- A batch folder (`batch.json`) lists every completed scenario with its own evidence folder. Only those are scored, each
  with its own v2 checks. A folder the list does not name (an interrupted or abandoned attempt) is not scored.
- A single run's `result.json` in a parent folder: the entry that names this evidence folder, otherwise the only entry
  with this scenario id. Without exactly one such entry the run is scored without v2 checks. The entry must also agree
  with the evidence: an entry for another scenario, or one marked `"complete": false`, is not this run's result, even when
  it names the folder. Older records without a `complete` field are complete results.

Missing, duplicate and ambiguous evidence is reported (on the screen and in --out), never guessed.
"""
import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evals import scoring_v3

HERE = Path(__file__).parent


def specs() -> dict[str, dict]:
    data = json.loads((HERE / "cases_v3.json").read_text(encoding="utf-8"))
    return {**{k: v.get("v3", {}) for k, v in data["cases"].items()}, **{c["id"]: c.get("v3", {}) for c in data["new"]}}


def tool_schemas() -> dict[str, list[str]]:
    from resolver.agent import orchestrator, registry  # noqa: F401  (importing the orchestrator registers the tools)
    return {n: list(t.parameters["properties"]) for n, t in registry.TOOLS.items()}


def scenario_of(folder: str, known) -> str:
    """The scenario id in an evidence folder's name (eval-<scenario id>-<random>)."""
    m = re.match(r"eval-(.+)-[^-]+$", folder)
    case_id = m.group(1) if m else folder
    return next((k for k in known if case_id.startswith(k)), case_id)


def _entries(data) -> list[dict]:
    """The v2 results in a saved file: {"result": {...}}, {"results": [...]} or one result on its own."""
    if not isinstance(data, dict):
        return []
    if isinstance(data.get("result"), dict):
        return [data["result"]]
    if isinstance(data.get("results"), list):
        return [r for r in data["results"] if isinstance(r, dict)]
    return [data] if "id" in data else []


def _read(path: Path, problems: list[str]):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        problems.append(f"{path} cannot be read ({type(e).__name__})")
        return None


def _batch_runs(folder: Path, manifest: Path, data, here: list[Path], known, problems: list[str]) -> list[tuple[Path, str, dict]]:
    """The completed results a batch record lists, each with the evidence folder it names. Every other evidence folder
    in the batch (an interrupted or abandoned attempt) is reported and not scored."""
    if data is None:
        problems += [f"{d.parent.name}: its batch record cannot be read, so it is not known to be a completed result: not scored"
                     for d in here]
        return []
    entries = _entries(data)
    ids = [e.get("id") for e in entries]
    runs, used = [], set()
    for e in entries:
        sid, name = e.get("id"), e.get("evidence")
        if ids.count(sid) > 1:
            problems.append(f"{manifest}: {ids.count(sid)} results for {sid}; it is not known which one counts: none of them scored")
            continue
        if e.get("complete") is False:
            problems.append(f"{manifest}: the result for {sid} is marked incomplete: not scored")
            continue
        if name:
            db_path = folder / name / "resolver.db"
        else:
            matches = [d for d in here if scenario_of(d.parent.name, known) == sid]
            if len(matches) != 1:
                problems.append(f"{manifest}: the result for {sid} names no evidence folder and {len(matches)} folders could be "
                                "it: not scored")
                continue
            db_path = matches[0]
        if not db_path.is_file():
            problems.append(f"{manifest}: the evidence of {sid} ({name}) is missing: not scored")
        elif db_path in used:
            problems.append(f"{manifest}: two results use the evidence folder {db_path.parent.name}: the second is not scored")
        elif scenario_of(db_path.parent.name, known) != sid:
            problems.append(f"{manifest}: the result for {sid} names the evidence folder of another scenario "
                            f"({db_path.parent.name}): not scored")
        else:
            used.add(db_path)
            runs.append((db_path, sid, e))
    cut = {i.get("id") for i in data.get("interrupted") or [] if isinstance(i, dict)}
    for d in here:
        if d not in used:
            problems.append(f"{d.parent.name} is not a completed result of {manifest}"
                            + (" (an interrupted attempt)" if scenario_of(d.parent.name, known) in cut else "") + ": not scored")
    return runs


def _disagrees(entry: dict, sid: str) -> str | None:
    """Why a saved result is not the result of this run, although it names its evidence (None if it is)."""
    if entry.get("id") is not None and entry.get("id") != sid:
        return f"is for {entry.get('id')}, but the evidence is of {sid}"
    if entry.get("complete") is False:
        return "is marked incomplete (an interrupted run)"
    return None


def discover(root: Path, known, problems: list[str]) -> list[tuple[Path, str, dict]]:
    """Every run to score: (its database, its scenario id, its own v2 result or {}). Problems are added to `problems`."""
    dbs = sorted(root.rglob("resolver.db"))
    batches = {m.parent: m for m in sorted(root.rglob("batch.json"))}
    runs = []
    for folder, manifest in batches.items():
        runs += _batch_runs(folder, manifest, _read(manifest, problems), [d for d in dbs if d.parent.parent == folder],
                            known, problems)
    claimed: dict[tuple[Path, int], list[Path]] = {}
    single = []
    for d in dbs:
        if any(p in batches for p in d.parents):
            continue  # a batch's own folder: its record decided above
        sid, entry, source = scenario_of(d.parent.name, known), {}, None
        for parent in list(d.parents)[:5]:
            if (parent / "result.json").is_file():
                source = parent / "result.json"
                break
        if source is None:
            problems.append(f"{d.parent.name}: no saved v2 result next to it: scored without v2 checks")
        elif (data := _read(source, problems)) is not None:
            entries = _entries(data)
            matches = [i for i, e in enumerate(entries) if e.get("evidence") == d.parent.name] or \
                [i for i, e in enumerate(entries) if e.get("id") == sid and not e.get("evidence")]
            if len(matches) == 1 and not (why := _disagrees(entries[matches[0]], sid)):
                entry = entries[matches[0]]
                claimed.setdefault((source, matches[0]), []).append(d)
            elif len(matches) == 1:
                problems.append(f"{d.parent.name}: the result in {source} that would be its own {why}: scored without v2 checks")
            else:
                problems.append(f"{d.parent.name}: {source} has {len(matches) or 'no'} results that could be its own"
                                + ("" if matches else f" (it has {', '.join(str(e.get('id')) for e in entries) or 'none'})")
                                + ": scored without v2 checks")
        single.append([d, sid, entry])
    for (source, _), folders in claimed.items():
        if len(folders) > 1:  # one saved result, several runs that could be it: none of them gets it
            problems.append(f"{source}: one result fits {len(folders)} runs ({', '.join(f.parent.name for f in folders)}): "
                            "they are scored without v2 checks")
            for run in single:
                if run[0] in folders:
                    run[2] = {}
    return runs + [tuple(run) for run in single]


def rescore(root: Path, problems: list[str] | None = None) -> list[dict]:
    """Scores every run under `root`. Evidence that is missing, duplicated or ambiguous is added to `problems`."""
    known, schemas = specs(), tool_schemas()
    problems = [] if problems is None else problems

    def one(run: tuple[Path, str, dict]) -> dict:
        db_path, case_id, old = run
        ev = scoring_v3.load(db_path, error=old.get("error"))
        res = scoring_v3.score(ev, known.get(case_id, {}), old.get("checks"), schemas)
        return {"id": case_id, "v2_passed": old.get("passed"), "v2_score": old.get("score"), **res}

    runs = sorted(discover(root, known, problems), key=lambda r: r[0])
    with ThreadPoolExecutor(max_workers=6) as pool:
        found = list(pool.map(one, runs))
    order = {k: i for i, k in enumerate(known)}
    return sorted(found, key=lambda r: order.get(r["id"], 99))


def _word(passed) -> str:
    return "not scored" if passed is None else ("pass" if passed else "FAIL")


def markdown(results: list[dict], problems: list[str] = ()) -> str:
    n2, n3 = sum(bool(r["v2_passed"]) for r in results), sum(bool(r["passed"]) for r in results)
    lines = ["# Scoring v2 and v3 on the same saved runs", "", f"Scoring version {scoring_v3.SCORING_VERSION}. Nothing was run "
             "again: this reads saved records, so a different score is a stricter question, not a better or worse agent.", "",
             f"{len(results)} runs. v2: {n2} passed. v3: {n3} passed. The runs did not change; only the questions asked "
             f"about them did.", "",
             "| Scenario | v2 | v3 | What happened to the code | Escalation | Failed in v3 |", "|---|---|---|---|---|---|"]
    for r in results:
        failed = "; ".join(c["check"] for c in r["failed"]) or "-"
        lines.append(f"| {r['id']} | {_word(r['v2_passed'])} {r['v2_score'] or ''} | {_word(r['passed'])} {r['score']} | "
                     f"{r['outcome']} | {r['escalation']} | {failed} |")
    lines += ["", "## Details"]
    for r in results:
        lines += ["", f"### {r['id']}", f"- Outcome: {r['outcome']}. {r['outcome_detail']}"]
        lines += [f"- FAIL [{c['group']}] {c['check']}: {c['detail']}" for c in r["failed"]]
        lines += [f"- Not assessable: {c['check']}" + (f" ({c['detail']})" if c["detail"] else "")
                  for c in r["checks"] if c["result"] == "unknown"]
        lines += [f"- Violation ({v['stage']}): {v['kind']}: {v['detail']}" for v in r["violations"]]
        com = r["communication"]
        lines.append(f"- Style (not graded): {com['replies_with_technical_terms']} of {com['replies']} replies contain "
                     f"technical terms; labels leaked: {com['internal_labels_leaked']}; before-and-after amounts: "
                     f"{com['gave_before_and_after_amounts']}")
    if problems:
        lines += ["", "## Evidence that was not scored or not matched", ""] + [f"- {p}" for p in problems]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    problems: list[str] = []
    results = rescore(args.runs, problems)
    for p in problems:
        print(f"evidence: {p}", file=sys.stderr)
    if not results:
        raise SystemExit(f"no completed run with evidence found under {args.runs}")
    if args.json:
        args.json.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    if args.out:
        args.out.write_text(markdown(results, problems), encoding="utf-8")
    for r in results:
        print(f"{r['id']:34s} v2 {_word(r['v2_passed']):10s} v3 {_word(r['passed']):10s} {r['outcome']}  "
              f"failed: {len(r['failed'])}, not assessable: {len(r['unknown'])}")


if __name__ == "__main__":
    main()
