"""Tool registry: declaration, argument validation, permission (risk) policy and execution.

Every tool call is validated, permission-checked, timed and written to the audit log.
Errors are returned to the model as tool results so it can self-correct; they never crash a turn.
"""
import json
import time
from dataclasses import dataclass, field
from typing import Callable

from resolver import config, db

# Risk levels. The agent may hold read/case_write/sandbox_write/external_write.
# There is deliberately NO tool with risk 'production_write': deploying a change is a human action.
RISKS = ("read", "case_write", "sandbox_write", "external_write")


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


def specs() -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in TOOLS.values() if allowed(t)]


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
            continue  # tolerate extra keys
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


def _truncate(text: str) -> str:
    limit = config.settings.tool_result_max_chars
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars; narrow your query to see more]"


def execute(ctx: ToolContext, name: str, args: dict | None, parse_error: str | None = None) -> tuple[bool, str]:
    started = time.monotonic()
    t = TOOLS.get(name)
    ok, result = False, ""
    if parse_error:
        result = f"ERROR: {parse_error}. Re-issue the call with a valid JSON object as arguments."
    elif t is None or not allowed(t):
        result = f"ERROR: unknown or disabled tool '{name}'. Available: {', '.join(x['function']['name'] for x in specs())}"
    else:
        args = args or {}
        errors = validate(t.parameters, args)
        if errors:
            result = "ERROR: invalid arguments: " + "; ".join(errors)
        else:
            try:
                out = t.fn(ctx, **{k: v for k, v in args.items() if k in t.parameters["properties"]})
                result = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str, indent=1)
                ok = True
            except ToolError as e:
                result = f"ERROR: {e}"
            except Exception as e:  # tool bug or infrastructure failure: report, don't crash the turn
                result = f"ERROR: tool failed unexpectedly ({type(e).__name__}: {e}). You may retry once or continue without it."
    result = _truncate(result)
    latency = int((time.monotonic() - started) * 1000)
    db.audit(f"tool.{name}", {"args": args if args is not None else None, "result": result[:1500],
                              "risk": t.risk if t else None},
             case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent", ok=ok, latency_ms=latency)
    return ok, result
