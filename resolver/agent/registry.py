"""Tool registry: declaration, argument validation, permission (risk) policy and execution.

Every tool call is validated, permission-checked, timed and written to the audit log.
Errors are returned to the model as tool results so it can self-correct; they never crash a turn.
"""
import difflib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from resolver import config, db, evidence, knowledge

# Risk levels. The agent may hold read/case_write/sandbox_write/external_write.
# There is deliberately NO tool with risk 'production_write': deploying a change is a human action.
RISKS = ("read", "case_write", "sandbox_write", "external_write")

# Added to the answer of a read tool. A tool that divides its answer into pages always keeps this much room free, so a page
# starts and ends at the same place whether or not a call has an ignored argument.
IGNORED_NOTE = "\n[ignored unknown argument {}]"
MAX_IGNORED_NAMES = 200
MAX_NOTE_CHARS = len(IGNORED_NOTE.format("x" * MAX_IGNORED_NAMES))


class ToolError(Exception):
    """A recoverable error explained to the model (bad input, guard violation)."""


@dataclass
class ToolContext:
    case_id: int
    turn_id: str
    events: list = field(default_factory=list)  # side-channel notes for the orchestrator


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    risk: str
    fn: Callable


TOOLS: dict[str, Tool] = {}


def tool(name: str, description: str, properties: dict, required: list[str] | None = None, risk: str = "read"):
    assert risk in RISKS, risk

    def wrap(fn):
        TOOLS[name] = Tool(name, description.strip(), {
            "type": "object", "properties": properties, "required": required or [],
        }, risk, fn)
        return fn
    return wrap


# Tools that only make sense at one stage. Leaving them out of other requests saves tokens on every model call; the
# system prompt says when they appear, and a call to one is still executed (the tools check their own preconditions).
REPAIR_TOOLS = {"propose_fix", "run_tests", "correct_test", "verify_fix", "open_pull_request"}
PRODUCT_TOOLS = {"update_prd", "record_decision", "flag_conflict"}


def offered(category: str | None, has_attempts: bool = False, has_product_work: bool = False) -> set[str]:
    """The tools worth describing to the model for a case in this state."""
    hide = set()
    if category != "bug" and not has_attempts:
        hide |= REPAIR_TOOLS
    if category in (None, "bug", "unclear") and not has_product_work:
        hide |= PRODUCT_TOOLS
    return {name for name in TOOLS if name not in hide}


def offered_for_case(case_id: int) -> set[str]:
    from resolver import db as _db
    row = _db.q1("SELECT classification, EXISTS(SELECT 1 FROM fix_attempts f WHERE f.case_id=c.id) AS attempts, "
                 "EXISTS(SELECT 1 FROM prds p WHERE p.case_id=c.id) OR EXISTS(SELECT 1 FROM decisions d WHERE d.case_id=c.id) "
                 "AS product FROM cases c WHERE id=?", (case_id,))
    return offered((row["classification"] or {}).get("category"), bool(row["attempts"]), bool(row["product"]))


def specs(names: set[str] | None = None) -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in TOOLS.values() if allowed(t) and (names is None or t.name in names)]


def unknown_arguments(schema: dict, args: dict, path: str = "") -> list[str]:
    """Argument names the tool does not have, at any depth, with the closest valid name."""
    props, out = schema.get("properties"), []
    if not props:  # a free-form object (for example API params or PRD sections)
        return out
    for key, val in args.items():
        prop = props.get(key)
        if prop is None:
            near = difflib.get_close_matches(key, props, n=1, cutoff=0.5)
            out.append(f"'{path}{key}'" + (f" (did you mean '{near[0]}'?)" if near else ""))
        elif isinstance(val, dict):
            out += unknown_arguments(prop, val, f"{path}{key}.")
        elif isinstance(val, list):
            for i, item in enumerate(val):
                if isinstance(item, dict):
                    out += unknown_arguments(prop.get("items", {}), item, f"{path}{key}[{i}].")
    return out


def allowed(t: Tool) -> bool:
    if t.risk == "sandbox_write" and not config.settings.autofix_enabled:
        # The example seed script may build its fixed fix attempts even where autofix is off (public mode); a model
        # turn never runs inside trusted_execution(), so the model still cannot reach these tools.
        from resolver import sandbox
        return sandbox.is_trusted()
    return True


_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def validate(schema: dict, args: dict, path: str = "") -> list[str]:
    errors = []
    for req in schema.get("required", []):
        if req not in args or args[req] is None:
            errors.append(f"missing required argument '{path}{req}'")
    for key, val in args.items():
        prop = schema.get("properties", {}).get(key)
        if prop is None:
            continue  # reported by unknown_arguments()
        t = prop.get("type")
        if t and val is not None:
            py = _TYPES[t]
            if t == "integer" and isinstance(val, float) and val.is_integer():
                args[key] = val = int(val)
            # bool is a subclass of int in Python: True must not pass as an id or an amount
            if (t in ("integer", "number") and isinstance(val, bool)) or not isinstance(val, py):
                errors.append(f"argument '{path}{key}' must be of type {t}")
                continue
        if "enum" in prop and val not in prop["enum"]:
            errors.append(f"argument '{path}{key}' must be one of {prop['enum']}")
        if t == "array" and "items" in prop and prop["items"].get("type") == "object":
            for i, item in enumerate(val or []):
                if not isinstance(item, dict):
                    errors.append(f"'{path}{key}[{i}]' must be an object")
                else:
                    errors.extend(validate(prop["items"], item, f"{path}{key}[{i}]."))
    return errors


# How far a structured result is shortened, step by step: the longest text allowed in it, the most entries in one list.
_STEPS = ((2000, 100), (1200, 60), (700, 40), (700, 20), (300, 20), (300, 10), (200, 6), (120, 6), (120, 3), (120, 1))


def as_json(out) -> str:
    return json.dumps(out, ensure_ascii=False, default=str, indent=1)


def _shorter(node, chars: int, entries: int):
    """The same structure with every field, but shorter texts and lists. What is missing is said in its place."""
    if isinstance(node, dict):
        return {k: _shorter(v, chars, entries) for k, v in node.items()}
    if isinstance(node, list):
        rest = len(node) - entries
        return [_shorter(v, chars, entries) for v in node[:entries]] + ([f"... {rest} more left out"] if rest > 0 else [])
    return knowledge.excerpt(node, chars) if isinstance(node, str) else node


def fit(out, limit: int) -> str:
    """A tool's result in at most `limit` characters. A structured one is shortened before it is written as JSON, never after:
    cutting the finished text would break it and lose whatever comes last."""
    text = out if isinstance(out, str) else as_json(out)
    if len(text) <= limit:
        return text
    if isinstance(out, str):
        shown = max(0, limit - 80)  # room for the note
        return text[:shown] + f"\n... [truncated {len(text) - shown} chars; narrow your query to see more]"
    plain = json.loads(text)
    for chars, entries in _STEPS:
        short = as_json(_shorter(plain, chars, entries))
        if len(short) <= limit:
            return short
    size = limit
    while True:  # hundreds of fields: only the beginning, as one text
        size = size * 3 // 4
        short = as_json({"note": f"result too large ({len(text)} characters): narrow your request", "beginning": text[:size]})
        if len(short) <= limit or not size:
            return short


_FIGURE = re.compile(r"(?<![\w.])\d[\d,]{2,}(?:\.\d+)?")


def figure_lines(text: str, lines: int = 100, chars: int = 160) -> list[str]:
    """The lines of a tool's answer that hold a figure of three or more digits, each with what stands next to it (a day, a code),
    shortened. The audit keeps only the beginning of an answer; these let claims.py find an amount that the agent read further on."""
    out = []
    for line in text.split("\n"):
        if _FIGURE.search(line):
            out.append(line.strip()[:chars])
            if len(out) >= lines:
                break
    return out


def _remember(ctx: ToolContext, name: str, args: dict, result: str) -> None:
    from resolver import findings
    try:
        findings.remember(ctx.case_id, name, args, result)
    except Exception as e:  # memory is a convenience: it must never fail the tool
        db.audit("findings.error", {"tool": name, "error": str(e)[:200]}, case_id=ctx.case_id, ok=False)


def execute(ctx: ToolContext, name: str, args: dict | None, parse_error: str | None = None) -> tuple[bool, str]:
    started = time.monotonic()
    t = TOOLS.get(name)
    ok, result, extra, note = False, "", [], ""
    if parse_error:
        result = f"ERROR: {parse_error}. Re-issue the call with a valid JSON object as arguments."
    elif t is None or not allowed(t):
        near = difflib.get_close_matches(name, TOOLS, n=2, cutoff=0.5)
        result = (f"ERROR: unknown or disabled tool '{name}'." + (f" Did you mean {' or '.join(near)}?" if near else "")
                  + f" Available: {', '.join(x['function']['name'] for x in specs())}")
    else:
        args = args or {}
        errors, extra = validate(t.parameters, args), unknown_arguments(t.parameters, args)
        if extra and t.risk != "read":  # nothing is saved with part of the input missing
            errors.append(f"unknown argument {', '.join(extra)}: nothing was saved. Put the information in one of "
                          f"{sorted(t.parameters['properties'])}, or leave it out")
        if errors:
            result = "ERROR: invalid arguments: " + "; ".join(errors)
        else:
            try:
                out = t.fn(ctx, **{k: v for k, v in args.items() if k in t.parameters["properties"]})
                if extra:
                    note = IGNORED_NOTE.format(", ".join(extra)[:MAX_IGNORED_NAMES])
                result = fit(out, config.settings.tool_result_max_chars - len(note))  # so the note itself is never cut off
                ok = True
                if t.risk == "read" and not extra:
                    _remember(ctx, name, args, out if isinstance(out, str) else as_json(out))
            except ToolError as e:
                result = f"ERROR: {e}"
            except Exception as e:  # tool bug or infrastructure failure: report, don't crash the turn
                result = f"ERROR: tool failed unexpectedly ({type(e).__name__}: {e}). You may retry once or continue without it."
    result = result + note if ok else fit(result, config.settings.tool_result_max_chars)
    latency = int((time.monotonic() - started) * 1000)
    reading = ok and t is not None and t.risk == "read"
    db.audit(f"tool.{name}", {"args": args if args is not None else None, "result": result[:1500],
                              "risk": t.risk if t else None,
                              # what was read beyond the stored beginning, so that a figure the agent saw can be found later
                              **({"figures": figure_lines(result[1500:])} if reading and len(result) > 1500 else {}),
                              # the amounts in the whole answer, each with its source, field, unit and day (resolver/evidence.py)
                              **({"observations": [o.stored() for o in evidence.from_tool(name, args, result, "")[:evidence.MAX_STORED]]}
                                 if reading else {})},
             case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent", ok=ok, latency_ms=latency)
    return ok, result
