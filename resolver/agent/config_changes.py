"""Exact setting changes for approval requests: what changes, from what, to what, and who must agree.

Policies name the settings they control and who has the final say in their front matter (`controls: a.b`,
`final_authority: compliance | finance`). Nothing here changes a setting: a person does that after approval."""
import difflib
import hashlib
import json

from resolver import db, sandbox

AUTHORITIES = ("compliance", "finance")
# "Give it to everyone" is never the narrowest way to let one team in.
BROAD_AUDIENCES = {"*", "all", "any", "everyone", "everybody", "public", "users", "user", "requester", "employees", "staff"}


class ChangeError(ValueError):
    pass


def policy_controls() -> dict[str, dict]:
    """{policy or document id: {authority, keys}} for every active item that names a final authority."""
    out = {}
    for row in db.q("SELECT id, meta FROM knowledge WHERE status='active'"):
        meta = row["meta"] if isinstance(row["meta"], dict) else {}
        who = str(meta.get("final_authority", "")).strip().lower()
        if who in AUTHORITIES:
            out[row["id"]] = {"authority": who, "keys": [k.strip() for k in str(meta.get("controls", "")).split(",") if k.strip()]}
    return out


def controlled_by(keys: list[str]) -> dict[str, dict[str, str]]:
    """{authority: {setting: policy id}} for the settings a request touches."""
    out: dict[str, dict[str, str]] = {}
    for pid, rule in policy_controls().items():
        for k in keys:
            if any(k == c or k.startswith(c + ".") or c.startswith(k + ".") for c in rule["keys"]):
                out.setdefault(rule["authority"], {})[k] = pid
    return out


def _settings() -> dict:
    return json.loads((sandbox.ensure_prod() / "config" / "settings.json").read_text(encoding="utf-8"))


def _flatten(node, prefix="") -> dict:
    if not isinstance(node, dict):
        return {prefix: node}
    out = {}
    for k, v in node.items():
        if not k.startswith("_"):
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else k))
    return out


def current_value(setting: str):
    flat = _flatten(_settings())
    if setting not in flat:
        near = difflib.get_close_matches(setting, flat, n=3, cutoff=0.3)
        raise ChangeError(f"there is no setting '{setting}'" + (f"; did you mean {', '.join(near)}?" if near else
                                                               f"; settings: {', '.join(sorted(flat))}"))
    return flat[setting]


def _parse(value):
    if isinstance(value, str) and value.strip()[:1] in '[{"0123456789-tfn':
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def prepare(changes: list[dict]) -> list[dict]:
    """[{setting, current, proposed}] with the current value read from production by Python, never from the model."""
    out = []
    for c in changes:
        now, new = current_value(c["setting"]), _parse(c["proposed_value"])
        if isinstance(now, list) and isinstance(new, str):
            new = [x.strip() for x in new.split(",") if x.strip()]
        if type(now) is not type(new) and not (isinstance(now, (int, float)) and isinstance(new, (int, float))):
            if isinstance(now, str):
                new = str(c["proposed_value"])
            else:
                raise ChangeError(f"'{c['setting']}' is currently {json.dumps(now)}: propose a value of the same kind")
        if new == now:
            raise ChangeError(f"'{c['setting']}' already has the value {json.dumps(now)}")
        if isinstance(new, str) and (not new.strip() or " or " in new.lower()):
            raise ChangeError(f"propose exactly one value for '{c['setting']}', not alternatives")
        if isinstance(new, list):
            broad = [x for x in new if x not in now and str(x).strip().lower() in BROAD_AUDIENCES]
            if broad:
                raise ChangeError(f"{', '.join(map(repr, broad))} would open '{c['setting']}' to everybody. Ask for the narrowest "
                                  f"role that solves the request (the role of the people who need it, e.g. 'ops_executive')")
        out.append({"setting": c["setting"], "current": now, "proposed": new})
    return out


def fingerprint(changes: list[dict]) -> str:
    return hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()[:16]


def stale(changes: list[dict]) -> list[str]:
    """Settings that no longer have the value the approver is shown as 'current'."""
    out = []
    for c in changes:
        try:
            if current_value(c["setting"]) != c["current"]:
                out.append(c["setting"])
        except (ChangeError, OSError, ValueError):
            out.append(c["setting"])
    return out
