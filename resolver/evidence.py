"""What was observed about amounts on a case, and whether an amount that a sentence vouches for is among it.

An earlier version accepted an amount as soon as the same number appeared somewhere in a record. A support reference, a denial, a question
or the ledger's figure could then "show" a dashboard amount. Now each observation says what it is:

  source  where the figure was seen: dashboard, report, database, logs (the live service) or ledger (the finance ledger)
  field   which figure: total_collected, by_channel.UPI, settled_amount, ... ("" when a person names no field)
  unit    money, count or id, from the name of the field; a count or an id never supports an amount
  scope   the days (YYYY-MM-DD) and codes (portfolio, channel) that it belongs to
  origin  a tool's answer, a check of the platform, or a person's statement (attributed: what they say they saw)
  at      when it was recorded

The observations come from structure: the JSON of the service's API, the columns of a database answer, the key=value pairs
of the service's logs, the fields of a verification, and the platform's own comparison template. A person's message counts
only for a plain statement that names where the figure was seen ("the dashboard shows ₹75,000"); a question, a denial or a
doubt observes nothing. Source code, a repair attempt's preview and the agent's own replies are not observations.

An amount is supported when a current observation with the same value has the source the sentence names (any source, if it
names none), a money unit (or an unnamed one) and the day and codes the sentence names. Current means: the latest observation
of that figure; for the live service only since the last deployment or reset (any case: production is shared); a person's
statement only until a tool or check measured the same source for the same day. A sentence that calls an amount correct,
true or verified needs the source of truth: the ledger, read by a tool or a check. A person's report does not make it so."""
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from resolver import db

LIVE = ("dashboard", "report", "database", "logs", "service")
MAX_STORED = 300   # observations kept with one audit row


@dataclass(frozen=True)
class Observation:
    source: str
    field: str
    value: Decimal
    unit: str
    scope: frozenset
    origin: str
    at: str

    def stored(self) -> list:
        return [self.source, self.field, str(self.value), self.unit, sorted(self.scope), self.origin]


# ------------------------------------------------------------------ what a field is

_ID = re.compile(r"(?:^|[_.\s])(?:ids?|ref|refs|reference|no|number|phone|mobile|pin|account|version)(?:$|[_.\s\]])|_id\b|^id$", re.I)
_COUNT = re.compile(r"count|transactions?|txns?|calls?|rows|days|attempts|combos|tests?|messages|^n$|num_|_n$|dpd", re.I)
_MONEY = re.compile(r"amount|total|sum|collected|settled|balance|due|paid|outstanding|value|price|fee|interest|inr|rupee|diff|by_channel", re.I)
_DATE = re.compile(r"\b(\d{4})-(\d\d)-(\d\d)")
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{1,15}$")
_NUM = re.compile(r"^-?\d+(?:\.\d+)?$")


def unit_of(field: str) -> str:
    leaf = re.split(r"[.\[]", field)[-1].strip("]") if field else ""
    for name in (leaf, field):
        if _ID.search(name):
            return "id"
        if _COUNT.search(name):
            return "count"
        if _MONEY.search(name):
            return "money"
    return "unknown"


def _dec(text) -> Decimal | None:
    try:
        return Decimal(str(text).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def _scope_of(values) -> set[str]:
    out = set()
    for v in values:
        if isinstance(v, str):
            out |= {f"{y}-{m}-{d}" for y, m, d in _DATE.findall(v)}
            if _CODE.match(v.strip()):
                out.add(v.strip())
    return out


# ------------------------------------------------------------------ observations from tools

def from_tool(name: str, args: dict, result: str, at: str) -> list[Observation]:
    """The amounts in the answer of a reading tool. Only tools that read the live service's data observe something; an
    answer for a repair attempt (attempt_id) is a preview of code that is not deployed, and source code observes nothing."""
    args = args if isinstance(args, dict) else {}
    if args.get("attempt_id") is not None or not isinstance(result, str) or result.startswith("ERROR"):
        return []
    try:
        if name == "call_service_api":
            return _api(args, result, at)
        if name == "query_database":
            return _table(str(args.get("sql", "")), result, at)
        if name == "read_logs":
            return _logs(result, at)
    except Exception:   # an answer of an unknown shape observes nothing; it must never break the tool
        return []
    return []


def _api(args: dict, result: str, at: str) -> list[Observation]:
    path = str(args.get("path", ""))
    source = "report" if re.search(r"report|export", path) else "dashboard" if "dashboard" in path else "service"
    params = {**{k: v for k, v in re.findall(r"[?&](\w+)=([^&]+)", path)}, **{k: str(v) for k, v in (args.get("params") or {}).items()}}
    base = _scope_of(params.values())
    try:
        data = json.loads(result)
    except ValueError:
        return _loose_json(result, source, base, at) + _comparison(result, at)
    out = []
    body = data.get("body", data) if isinstance(data, dict) else data
    _walk(body, "", base, "unknown", source, at, out)
    if isinstance(data, dict) and isinstance(data.get("whole_period_comparison"), str):
        out += _comparison(data["whole_period_comparison"], at)
    return out


def _walk(obj, path: str, scope: set[str], unit: str, source: str, at: str, out: list) -> None:
    if isinstance(obj, list):
        for item in obj:
            _walk(item, path, scope, unit, source, at, out)
        return
    if not isinstance(obj, dict):
        return
    scope = scope | _scope_of(v for v in obj.values() if isinstance(v, str))
    for key, v in obj.items():
        field = f"{path}.{key}" if path else str(key)
        own = unit_of(str(key))
        here = own if own != "unknown" else unit
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)):
            extra = {str(key)} if _CODE.match(str(key)) else set()
            out.append(Observation(source, field, _dec(v), here, frozenset(scope | extra), "tool", at))
        elif isinstance(v, (dict, list)):
            _walk(v, field, scope | ({str(key)} if _CODE.match(str(key)) else set()), here, source, at, out)


def _loose_json(text: str, source: str, scope: set[str], at: str) -> list[Observation]:
    """An answer that the audit cut after 1,500 characters: its "key": number pairs, with the days and codes of the text."""
    scope = scope | _scope_of(re.findall(r'"(?:date|day|business_date|portfolio|channel)"\s*:\s*"([^"]+)"', text))
    return [Observation(source, k, _dec(v), unit_of(k), frozenset(scope), "tool", at)
            for k, v in re.findall(r'"([A-Za-z_][\w]*)"\s*:\s*(-?\d+(?:\.\d+)?)', text)]


# "- all portfolios together, transactions: wrong on ... e.g. 2026-11-15 BNPL: service 32, reference 34"
_COMPARED = re.compile(r"(?P<metric>[a-z_]+)(?: \w+)*:[^\n]*?\be\.g\. (?P<day>\d{4}-\d\d-\d\d)(?: (?P<code>[A-Z][A-Z_]{1,11}))?: service (?P<service>-?[\d.]+), reference (?P<ref>-?[\d.]+)")


def _comparison(text: str, at: str) -> list[Observation]:
    """The platform's comparison of the live service with the ledger, which names both figures for a day."""
    out = []
    for m in _COMPARED.finditer(text or ""):
        scope = frozenset({m["day"]} | ({m["code"]} if m["code"] else set()))
        unit = unit_of(m["metric"])
        out += [Observation("dashboard", m["metric"], _dec(m["service"]), unit, scope, "check", at),
                Observation("ledger", m["metric"], _dec(m["ref"]), unit, scope, "check", at)]
    return [o for o in out if o.value is not None]


def _table(sql: str, result: str, at: str) -> list[Observation]:
    lines = [ln for ln in result.split("\n") if ln.strip()]
    if len(lines) < 2:
        return []
    cols = [c.strip() for c in lines[0].split(" | ")]
    ledger_only = re.search(r"\bfinance_ledger\b", sql, re.I) and not re.search(r"\b(?:payments|loans)\b", sql, re.I)
    out = []
    for line in lines[1:]:
        cells = [c.strip() for c in line.split(" | ")]
        if len(cells) != len(cols):
            continue
        scope = frozenset(_scope_of(cells))
        for col, cell in zip(cols, cells):
            if _NUM.match(cell):
                source = "ledger" if ledger_only or re.search(r"ledger|settled", col, re.I) else "database"
                out.append(Observation(source, col, _dec(cell), unit_of(col), scope, "tool", at))
    return out


def _logs(result: str, at: str) -> list[Observation]:
    out = []
    for line in result.split("\n"):
        pairs = re.findall(r"\b([a-z_]+)=([^\s]+)", line)
        if not pairs:
            continue
        scope = frozenset(_scope_of(v for _, v in pairs))
        for key, v in pairs:
            if _NUM.match(v.lstrip("+")):
                source = "dashboard" if key.startswith("dashboard") else "ledger" if key.startswith("ledger") else "logs"
                out.append(Observation(source, key, _dec(v.lstrip("+")), unit_of(key), scope, "tool", at))
    return out


def _table_again(head: str, figures: list[str]) -> str:
    """An older audit row: its stored beginning and the lines with figures that were kept after it."""
    lines = head.split("\n")
    known = set(lines)
    return "\n".join(lines + [f for f in figures if f not in known])


# ------------------------------------------------------------------ observations from people

AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s?(\d[\d,]*(?:\.\d+)?)|(?<![\w.,-])(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?)(?![\w,-])", re.I)
_SOURCES = [("dashboard", r"dashboards?"), ("ledger", r"ledgers?|books"), ("report", r"reports?|exports?"), ("database", r"database|tables?"),
            ("logs", r"logs?")]
_SOURCE_WORD = re.compile("|".join(rf"(?P<{name}>\b(?:{words})\b)" for name, words in _SOURCES), re.I)
# a statement that observes nothing: a question, a denial, a doubt, a wish or a condition
_NOT_OBSERVED = re.compile(r"\?|\b(?:not|never|no|none|neither|nor|cannot|without|if|whether|unless|maybe|perhaps|might|may|could|should|would|"
                           r"think|guess|suppose|unsure|unclear|wonder|expect\w*|hope\w*|want\w*|supposed|instead of|rather than)\b|n['’]t\b", re.I)


def source_named(text: str, before: int | None = None) -> str | None:
    """The source a sentence names: the nearest one before the given position, otherwise the first one."""
    found = [(m.start(), m.lastgroup) for m in _SOURCE_WORD.finditer(text)]
    if not found:
        return None
    if before is not None and (earlier := [s for at, s in found if at < before]):
        return earlier[-1]
    return found[0][1]


def from_person(text: str, at: str) -> list[Observation]:
    """What a person says a source shows. Each sentence for itself; each amount belongs to the nearest source named before it."""
    out = []
    for sent in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        if _NOT_OBSERVED.search(sent):
            continue
        scope = frozenset(dates_in(sent) | codes_in(sent))
        for m in AMOUNT.finditer(sent):
            source = source_named(sent, m.start())
            value = _dec(m.group(1) or m.group(2))
            if source and value is not None:
                out.append(Observation(source, "", value, "money", scope, "person", at))
    return out


# ------------------------------------------------------------------ the days and codes a sentence names

_MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
_MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)? (?:of )?{_MONTH}(?: (\d{{4}}))?\b|\b{_MONTH} (\d{{1,2}})(?:st|nd|rd|th)?\b(?:,? (\d{{4}}))?", re.I)
NOT_A_CODE = {"PR", "AP", "TKT", "CF", "UTC", "IST", "INR", "RS", "ID", "OK", "AM", "PM", "API", "SQL", "PRD", "KYC", "SMS", "I"}


def dates_in(text: str) -> set[str]:
    """Days as YYYY-MM-DD, or ????-MM-DD when no year is named."""
    out = {f"{y}-{m}-{d}" for y, m, d in _DATE.findall(text)}
    for m in _DAY_MONTH.finditer(text):
        day, month, year = (m[1], m[2], m[3]) if m[1] else (m[5], m[4], m[6])
        out.add(f"{year or '????'}-{_MONTHS[month[:3].lower()]:02d}-{int(day):02d}")
    return out


def codes_in(text: str) -> set[str]:
    return {c for c in re.findall(r"\b(?-i:[A-Z][A-Z_]{1,11})\b", text) if c not in NOT_A_CODE}


_A_DAY = re.compile(r"^(?:\d{4}|\?{4})-\d\d-\d\d$")


def _same_day(day: str, scope: frozenset) -> bool:
    """The same day; a day named without its year matches that day of any year."""
    return any(_A_DAY.match(s) and s[5:] == day[5:] and (s[:4] == day[:4] or "????" in (s[:4], day[:4])) for s in scope)


# ------------------------------------------------------------------ all observations of a case

def production_changed_at() -> str:
    """When the live service last changed: a deployment, a reset, or a repair taken out by one."""
    row = db.q1("SELECT ts, id FROM audit_log WHERE action IN ('deploy.merged', 'deploy.reverted', 'sandbox.reset') ORDER BY id DESC LIMIT 1")
    return f"{row['ts']}#{row['id']:012d}" if row else ""     # the same order as the readings (of_case): a change in the same second counts


def of_case(case_id: int) -> list[Observation]:
    case = db.get_case(case_id)
    out = from_person(case["description"], case["created_at"])
    for m in db.q("SELECT content, created_at FROM messages WHERE case_id=? AND author_type='user'", (case_id,)):
        out += from_person(m["content"], m["created_at"])
    for a in db.q("SELECT id, action, details, ts FROM audit_log WHERE case_id=? AND action LIKE 'tool.%' AND ok=1", (case_id,)):
        d = a["details"] if isinstance(a["details"], dict) else {}
        at = f"{a['ts']}#{a['id']:012d}"                    # readings in the same second keep their order
        if "observations" in d:                              # stored with the row (newer rows), from the whole answer
            for s in d["observations"] or []:
                if (v := _dec(s[2])) is not None:
                    out.append(Observation(s[0], s[1], v, s[3], frozenset(s[4]), s[5] if len(s) > 5 else "tool", at))
            continue
        name, result = a["action"][5:], d.get("result")       # an older row: its stored beginning and figure lines
        if isinstance(result, str):
            text = _table_again(result, d.get("figures") or []) if name == "query_database" else result + "\n" + "\n".join(d.get("figures") or [])
            out += from_tool(name, d.get("args") or {}, text, at)
    for f in db.q("SELECT text, created_at FROM findings WHERE case_id=? AND kind='comparison'", (case_id,)):
        out += _comparison(f["text"], f["created_at"])
    for v in db.q("SELECT mismatches, created_at FROM verifications WHERE case_id=?", (case_id,)):
        for m in v["mismatches"] or []:
            if isinstance(m, dict) and (value := _dec(m.get("expected"))) is not None:
                scope = frozenset({m.get("date") or "", m.get("portfolio") or ""} - {""})
                out.append(Observation("ledger", str(m.get("field", "")), value, unit_of(str(m.get("field", ""))), scope, "check", v["created_at"]))
    return out


def current(observations: list[Observation]) -> list[Observation]:
    """What is still true now. The live service only since its last change; per figure only its latest observation; a person's
    statement only until a tool or check observed the same source for the same day."""
    since = production_changed_at()
    live = [o for o in observations if o.source not in LIVE or o.at >= since]
    newest: dict[tuple, str] = {}                     # per figure, when it was last read; the rows of one reading are all current
    for o in live:
        if o.origin != "person":
            key = (o.source, o.field, o.scope)
            newest[key] = max(newest.get(key, ""), o.at)
    measured = [o for o in live if o.origin != "person" and o.at == newest[(o.source, o.field, o.scope)]]
    people = [p for p in live if p.origin == "person" and not any(
        m.source == p.source and m.at > p.at and m.unit in ("money", "unknown")
        and (not p.scope or p.scope & m.scope or any(_same_day(d, m.scope) for d in p.scope if "-" in d))
        for m in measured)]
    return measured + people


# ------------------------------------------------------------------ a claimed amount

# "after the correction is deployed" names the repair; it does not call an amount correct (a live run lost a true figure that way)
_TRUTH = re.compile(r"\b(?:correct(?!ions?\b)\w*|accurate\w*|right|true|actual|real|verified|confirmed|certified|official|definitive|guaranteed)\b", re.I)
_TOTAL = re.compile(r"\btotals?\b", re.I)


@dataclass(frozen=True)
class Claim:
    value: Decimal
    source: str | None
    days: frozenset
    codes: frozenset
    truth: bool
    total: bool


def claim(sentence: str, amount_at: int, amount_text: str) -> Claim | None:
    raw = AMOUNT.match(amount_text)
    value = _dec(next(g for g in raw.groups() if g)) if raw else None
    if value is None:
        return None
    return Claim(value, source_named(sentence, amount_at), frozenset(dates_in(sentence)), frozenset(codes_in(sentence)),
                 bool(_TRUTH.search(sentence)), bool(_TOTAL.search(sentence)))


def supports(o: Observation, c: Claim) -> bool:
    if o.value != c.value or o.unit not in ("money", "unknown") or o.source == "candidate":
        return False
    if c.source and o.source != c.source:
        return False
    if c.truth and not (o.source == "ledger" and o.origin in ("tool", "check")):
        return False                                  # correct, true, verified: only the source of truth, measured
    if any(not _same_day(d, o.scope) for d in c.days):
        return False
    names = set(re.split(r"[.\[\]]", o.field)) | set(o.scope)
    if any(code not in names for code in c.codes):
        return False
    if c.total and not c.codes and "." in o.field:   # "the total" is not one channel's part of it
        return False
    return True


def supported(c: Claim, observations: list[Observation]) -> bool:
    return any(supports(o, c) for o in observations)
