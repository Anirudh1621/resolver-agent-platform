"""Measure what each model call carries and how long the recorded live runs took (offline, no API key).

    python -m evals.measure

Prints, from the recorded eval runs: model calls, prompt tokens per call and wall time per call; and, from the
current code: the size of the tool definitions and of the first-turn system prompt and case file. Token counts for
the current code are estimates (characters / 4); the recorded runs report the provider's own counts.
"""
import json
import os
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def recorded_runs(pattern: str = "*.json") -> list[dict]:
    rows = []
    for f in sorted((ROOT / "evals" / "results").glob(pattern)):
        data = json.loads(f.read_text(encoding="utf-8"))
        for r in data.get("results", []):
            if r.get("llm_calls"):
                rows.append({"run": f.stem, "case": r["id"], "calls": r["llm_calls"], "prompt": r["prompt_tokens"],
                             "completion": r["completion_tokens"], "seconds": r["wall_seconds"]})
    return rows


def current_prompt_sizes() -> dict:
    os.environ.update({"RESOLVER_DATA_DIR": tempfile.mkdtemp(prefix="measure-"), "BACKGROUND_WORKERS": "false",
                       "DEMO_EXAMPLES": "false"})
    from resolver import auth, config, workflow
    config.reload_settings()
    workflow.startup()
    from resolver.agent import orchestrator, registry  # noqa: F401
    from resolver.agent.context import build_messages
    cid = workflow.create_case(auth.get_user("riya"), "The collection dashboard is showing incorrect numbers.", wake=False)
    size = lambda names=None: len(json.dumps(registry.specs(names))) // 4  # noqa: E731
    text = sum(len(m["content"] or "") for m in build_messages(cid))
    from resolver.agent.prompts import SYSTEM_PROMPT
    return {"tools": len(registry.specs()), "all_tool_tokens_est": size(),
            "tool_tokens_by_stage_est": {"not classified": size(registry.offered(None)), "bug": size(registry.offered("bug")),
                                         "feature": size(registry.offered("new_feature")),
                                         "configuration": size(registry.offered("config_or_operational"))},
            "system_prompt_tokens_est": len(SYSTEM_PROMPT) // 4, "first_turn_text_tokens_est": text // 4}


def main():
    rows = recorded_runs()
    if rows:
        per_call = [r["prompt"] / r["calls"] for r in rows]
        secs = [r["seconds"] / r["calls"] for r in rows]
        print(f"recorded case runs: {len(rows)}")
        print(f"prompt tokens per model call: median {statistics.median(per_call):.0f}, max {max(per_call):.0f}")
        print(f"wall seconds per model call:  median {statistics.median(secs):.1f} (includes free-tier spacing)")
        by_case: dict[str, list] = {}
        for r in rows:
            by_case.setdefault(r["case"].split("-")[0], []).append(r)
        for case, rs in sorted(by_case.items()):
            print(f"  {case:4s} runs={len(rs)} calls/run={statistics.mean(r['calls'] for r in rs):.0f} "
                  f"prompt tokens/run={statistics.mean(r['prompt'] for r in rs):,.0f}")
    print("current code:", current_prompt_sizes())


if __name__ == "__main__":
    main()
