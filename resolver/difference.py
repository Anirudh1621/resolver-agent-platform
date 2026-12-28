"""Does a reason really say how two similar reports differ?

A likely duplicate may only be set aside with a difference somebody can check. A word like "date" or a number proves nothing:
"both have the same date", "I cannot tell whether the date differs" and "I looked for 10 minutes" contain them, too. So the
reason is read clause by clause, in four steps:

  1. A clause that says "I do not know", "the same", "no difference", or that talks about the work or about when a report was
     written, says nothing about a difference and is left out.
  2. What remains is sorted: what is said about THIS case, about the OTHER one, and what is excluded ("not the screen").
  3. A difference is a statement about this case that the other report does not share: a concrete thing or value (the export
     file, BNPL, 3 November), two sides that name different things (this month, that day), or "another day" when the two
     reports really name different days.
  4. It is `supported` if the people on this case described it: every day, sum and thing the reason names must be in what they say their
     report is about. What they denied, doubted, or called fine is no support. Otherwise it is only the agent's word, and it has to be
     confirmed (duplicates.py).

It is a reading aid with English rules, not a judgement: a false statement in the right form is not recognised as false
(docs/LIMITATIONS.md). When in doubt the answer is "no difference", because then the match stays open and nothing is lost."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    differs: bool             # the reason states a difference
    supported: bool = False   # and the reports themselves show it


NONE = Verdict(False)

_REFS = re.compile(r"\b(?:case|cases|report|ticket|match|TKT|PR|AP)\b[-\s]*#?\d+|#\d+|\bmatch-[0-9a-f]+|\[Removed by the platform:[^\]]*\]", re.I)

# ---- step 1: clauses that cannot state a difference

# not knowing makes the whole sentence worthless as a reason, also "the other report does not say which day"
_UNKNOWN = re.compile(
    r"\b(?:can ?not|can['’]?t|could ?n['’]?t|could not|unable to|impossible to|hard to|difficult to|not (?:possible|able) to|no way to)\b.{0,20}\b"
    r"(?:tell|say|judge|know|determine|decide|confirm|exclude|rule out|distinguish|verify|check|find (?:any|a|out))\b|"
    r"\b(?:not|n['’]t) (?:\w+ )?(?:sure|certain|clear|known|confirmed|verified|know|understand)\b|\b(?:unsure|uncertain|unclear|unknown|unconfirmed|unverified|no idea|whether|"
    r"i (?:think|believe|assume|suppose|guess|suspect)|we (?:think|believe|assume|suppose|guess|suspect)|assum\w+|to be (?:confirmed|checked|clarified))\b|"
    r"\b(?:need|needs|have|has|remains?|still) to (?:be )?(?:ask|check|confirm|clarif|verif|determin|investigat|see)\w*\b|"
    r"\b(?:does|do|did)(?: not|n['’]t) (?:say|mention|give|name|specify|state|tell|contain|include)\b|\b(?:unspecified|not (?:specified|given|mentioned|stated|named))\b|"
    r"\b(?:has|have|gives?|names?|mentions?|states?) no (?:\w+ )?(?:day|date|period|month|screen|page|portfolio|amount|figure|detail|information)s?\b|\?\s*$", re.I)
_HEDGE = re.compile(r"(?i:\b(?:might|maybe|perhaps|possibly|probably|presumably|likely|could|would|seems?|appears? to|apparently|supposedly)\b)|(?<!in )(?<!\d )\bmay\b(?! \d)")
_SAME = re.compile(
    r"\b(?:same|identical\w*|equal(?:ly)?|both|either|neither|alike|similar\w*|likewise|as well|in common|common to|shares?|shared|overlap\w*|indistinguishable|coincid\w*|"
    r"interchangeable|duplicates?|each other|one another|together|correspond\w*|also|agree)\b|\btoo\W*$|\bmatch(?:es|ing)? (?:the other|that one|it)\b|"
    r"\b(?:no|not|zero|without|nothing|never|n['’]t|hardly|barely|scarcely)\b(?: \w+){0,3} (?:differ\w*|distinct\w*|distinguish\w*|discrepan\w*|deviat\w*|contrast\w*|apart|separat\w*|another|other)\b|"
    r"\bdiffer\w*\b.{0,15}\b(?:nothing|not|none|zero|nil)\b", re.I)
# who works on it, how long, or when a report was written: true, and no difference between two problems
_WORK = re.compile(
    r"^\W*(?:i|we|my|our|resolver|the agent|engineering|the (?:engineers?|team|platform))\b|\b(?:handled|handling|working on|worked on|in progress|assigned|investigat\w+|repair\w*|"
    r"attempts?|looked|reviewed|compared|spent|read|minutes?|seconds?|hours? ago|similarity|score|priority|urgen\w+)\b|"
    r"(?:\b(?:report|case|ticket|request|complaint|this|it|one|other)\b|^\W*that\b)(?: \w+){0,2} (?:(?:was|were|is|has been|came|arrived|got) )?(?:filed|submitted|received|created|raised|logged|opened|"
    r"written|entered|registered|reported|sent|came in|arrived)\b", re.I)
_FOUND_THAT = re.compile(r"^\W*(?:after \w+(?: \w+){0,5}, )?(?:i|we) (?:\w+ )?(?:found|see|saw|checked|noticed|know|read|learned|confirmed|verified)(?: out)? (?:that )?(?=(?:this|here|the|it|that)\b)", re.I)
# "the export file is not affected": what the clause names is not what the case is about
_NOT_INVOLVED = re.compile(r"\b(?:is|are|was|were)(?: not|n['’]t) (?:\w+ )?(?:affected|involved|concerned|mentioned|part|relevant|meant|touched|in question|the (?:issue|problem|topic|cause))\b", re.I)

# ---- step 2: which side a clause is about

_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSE = re.compile(r"[,;:()]\s*|\s[-–—]\s|\b(?:and|while|whereas|whilst|but|although|though|however|yet|because|since|so)\b", re.I)
_OTHER_SIDE = re.compile(r"\b(?:the|that|an) (?:other|first|earlier|older|original|existing|previous|former)\b(?! (?:hand|day|portfolio|screen|page|channel)\b)|\bthat (?:one|case|report|person|requester)\b|\bthere\b(?! (?:is|are|was|were)\b)", re.I)
_THIS_SIDE = re.compile(r"\b(?:here|this (?:one|case|report|requester|user|person|time|request|customer)|the (?:requester|second|later|newer|latter|new one))\b", re.I)
_EXCLUDED = re.compile(r"\b(?:rather than|instead of|unlike|as opposed to|and not)\b|(?:^\W*|\b(?:is|are|was|were|it['’]s)(?: \w+)? |\bis)(?:not|n['’]t)\b(?= (?:about|on|for|in|at|of|with|the|a|an|every|all|only|just|to)\b)", re.I)
_ABSENT = re.compile(r"\b(?:no|without|nothing|none|never)\b", re.I)

# ---- step 3: what can differ

# Kinds of things. The kind alone ("the date") is no difference; two sides that name different kinds are ("the file, not the screen").
_KINDS = {
    "day": "day date daily", "week": "week weekly", "month": "month monthly", "quarter": "quarter quarterly", "year": "year yearly annual", "period": "period range",
    "screen": "screen page dashboard view tab", "amount": "amount total sum value figure number balance", "count": "count quantity", "average": "average mean",
    "percentage": "percentage percent ratio rate share", "portfolio": "portfolio segment", "channel": "channel", "region": "region branch city state", "loan": "loan account",
    "payment": "payment transaction", "borrower": "borrower customer", "call": "call", "message": "message notification", "button": "button link", "setting": "setting configuration",
    "report": "report summary", "ledger": "ledger book", "service": "service system app application", "time": "time hour", "chart": "chart graph diagram",
}
# Concrete things and symptoms: naming one for this case says something, unless the other report has it as well.
_THINGS = {
    "export": "export download csv excel pdf spreadsheet", "file": "file attachment", "upload": "upload import", "email": "email mail", "sms": "sms", "whatsapp": "whatsapp", "template": "template",
    "login": "login password signin otp", "access": "permission access role authorisation authorization", "dialer": "dialer dialler", "missing": "missing absent disappeared",
    "blank": "blank empty", "slow": "slow timeout loading performance", "crash": "crash freeze", "sorting": "sorting order", "filter": "filter", "search": "search", "layout": "layout theme colour color font design",
    "language": "language translation spelling", "late": "late delayed delay", "early": "early", "rounding": "rounding decimal", "currency": "currency", "timezone": "timezone", "bnpl": "bnpl", "upi": "upi",
    "cash": "cash", "nach": "nach", "refund": "refund reversal", "monday": "monday", "tuesday": "tuesday", "wednesday": "wednesday", "thursday": "thursday", "friday": "friday", "saturday": "saturday",
    "sunday": "sunday", "weekend": "weekend",
}
_CANON = {w: name for table in (_KINDS, _THINGS) for name, words in table.items() for w in words.split()}
# Words that never make a difference: grammar, politeness, and saying that something is wrong or reported
_EMPTY = set("""a an the and or of to in on for is are was were be been being it its this that these those with as at by from not no yes we our you your they their them he she his her i me my can cannot
could should would will shall do does did done have has had but if then than too very just into about over after before when what which who whom whose how why where there here all any some every each
more most much many few less least other others another one ones first second last next only own same up down out off again further once still already now ever never also both between per via
case cases issue problem bug defect error fault topic matter subject question request requester requesters reporter person people user users someone somebody colleague staff team manager
describe describes described concern concerns concerned affect affects affected cover covers covered relate relates related involve involves involved say says said mean means meant state states
stated mention mentions mentioned claim claims claimed write writes wrote written see sees saw seen show shows showed shown showing look looks get gets got make makes made give gives given
use uses used go goes went come comes came happen happens happened occur occurs find found want wants need needs ask asks asked tell tells told think thinks believe
wrong incorrect right correct different difference differences differ differs separate separately distinct unrelated independent specific particular certain various several additional extra new old
whole entire part single full mostly most main real actual actually really simply clearly obviously completely entirely totally genuinely please hello thanks thank dear kindly regards urgent important
quick soon today details detail information info text wording word words phrase title description number numbers thing things something anything everything nothing way kind type sort sorts reason
mismatch match matches matched matching off bad broken work works working worked fix fixes fixed repair repaired handle handled start started finish resolve resolved solve solved track investigate check
checked compare compared regression test tests testing engineering engineer duplicate similar""".split())

_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_ISO = re.compile(r"\b\d{4}-(\d\d)-(\d\d)\b")
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? {_MONTH}\b", re.I)
_MONTH_DAY = re.compile(rf"\b{_MONTH} (\d{{1,2}})(?:st|nd|rd|th)?\b(?! ?\d{{3}})", re.I)
_MONTH_ONLY = re.compile(rf"\b(?:(?:in|for|of|during|since|until|from|to|all|whole|entire|this|last|early|late|mid|means?|covers?)[ -]){_MONTH}\b|\b(january|february|april|june|july|august|september|october|november|december)\b", re.I)
_MONEY = re.compile(r"(?:₹|\brs\.?|\binr)\s?(\d[\d,]*(?:\.\d+)?)|\b(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?)\b|\b(\d[\d,]*(?:\.\d+)?) (?:rupees|lakhs?|crores?)\b", re.I)
_RECORD = re.compile(r"\b[A-Z]{1,4}-\d{3,}\b")
_SIGN_IN = re.compile(r"\b(?:log|sign)(?:s|ged|ging|ning|ned)? (?:in|on)\b", re.I)
_ANOTHER = re.compile(r"\b(?:another|a different|different|(?:not|n['’]t) (?:on |in |for |about )?the same|other than) (\w+)|\b(\w+) (?:is|are) (?:different|another)\b|\b(\w+) differs?\b", re.I)


@dataclass
class _Said:
    words: set[str]
    values: set[tuple]


def _word(w: str) -> str:
    """One name for words that mean the same here, without their ending."""
    for form in (w, w[:-1] if w.endswith("s") else w, re.sub(r"(?:es|ed|ing)$", "", w), re.sub(r"p?p(?:ed|ing)$", "p", w), re.sub(r"(?:ed|ing)$", "e", w), re.sub(r"ly$", "", w)):
        if form in _CANON:
            return _CANON[form]
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _read(text: str) -> _Said:
    """The words and the values (days, months, sums, record numbers) of a text."""
    values = {("day", int(m), int(d)) for m, d in _ISO.findall(text)}
    month = {name[:3]: i + 1 for i, name in enumerate(_MONTHS)}
    values |= {("day", month[m[:3].lower()], int(d)) for d, m in _DAY_MONTH.findall(text)} | {("day", month[m[:3].lower()], int(d)) for m, d in _MONTH_DAY.findall(text)}
    text = _SIGN_IN.sub(" login ", text)
    rest = _MONTH_DAY.sub(" ", _DAY_MONTH.sub(" ", _ISO.sub(" ", text)))
    values |= {("month", month[(a or b)[:3].lower()]) for a, b in _MONTH_ONLY.findall(rest)}
    values |= {("sum", float(next(filter(None, found)).replace(",", ""))) for found in _MONEY.findall(rest)}
    values |= {("record", r) for r in _RECORD.findall(rest)}
    names = {n for i, n in enumerate(_MONTHS) if n != "may"} | {n[:3] for n in _MONTHS}
    return _Said({_word(w) for w in re.findall(r"[a-z]{2,}", rest.lower()) if w not in _EMPTY and w not in names}, values)


def _shared(value: tuple, theirs: _Said) -> bool:
    """The other report has the same value, or a month that contains the day (or the other way round)."""
    return value in theirs.values or value[0] == "day" and ("month", value[1]) in theirs.values or \
        value[0] == "month" and any(v[0] == "day" and v[1] == value[1] for v in theirs.values)


def _periods(said: _Said) -> set:
    return {v for v in said.values if v[0] in ("day", "month")}


def _really_another(kind: str, here: _Said, there: _Said) -> bool:
    """'Another day' is a difference if both reports name days or months, and they have none in common."""
    if _word(kind) in ("day", "month", "period", "week", "quarter"):
        mine, theirs = _periods(here), _periods(there)
    elif _word(kind) in ("amount", "loan", "payment", "borrower"):
        wanted = "sum" if _word(kind) == "amount" else "record"
        mine, theirs = ({v for v in s.values if v[0] == wanted} for s in (here, there))
    elif _word(kind) in ("portfolio", "channel"):
        names = {"bnpl", "pl", "cc"} if _word(kind) == "portfolio" else {"upi", "cash", "nach"}
        mine, theirs = here.words & names, there.words & names
        return bool(mine and theirs and not mine & theirs)
    else:
        return False
    return bool(mine and theirs) and not any(_shared(v, there) for v in mine)


# ---- step 4: what the people on the case say their report is about

_GREETS = re.compile(r"\b(?:good (?:morning|afternoon|evening|day)|happy \w+|have a \w+ \w+)\b", re.I)
_NOT_SURE = re.compile(r"\b(?:(?:do|does|did)(?: not|n['’]t) know|not (?:sure|certain)|unsure|no idea|whether|maybe|perhaps|might|can(?:not|['’]t| not) (?:say|tell))\b", re.I)
_ASKS_BACK = re.compile(r"^\W*(?:what|why|which|who|how|do you mean|did you mean|are you|is (?:it|this|that)|does (?:it|this|that)|should i|do i)\b.*\?", re.I)
_DENIES = re.compile(r"\b(?:nothing to do with|(?:is|was|are|were)(?: not|n['’]t) (?:\w+ )?(?:about|the|affected|involved|in|on|for|a|an)\b|(?:never|did(?: not|n['’]t)|have(?: not|n['’]t)) (?:\w+ )?(?:said|say|mention\w*|mean\w*|use\w*|talk\w*)|no (?:problems?|issues?|trouble) (?:with|in|on)|neither|rather than|instead of)\b", re.I)
_FINE = re.compile(r"(?<!not )(?<!n['’]t )\b(?:fine|ok(?:ay)?|correct|right|good|normal|unaffected|perfect(?:ly)?|as expected|in order|no problems?|works?|working)\b", re.I)
_NEGATED_FINE = re.compile(r"\b(?:not|never|no longer|stopped)\b|n['’]t\b", re.I)
_ONE_THING = [{"export", "file"}, {"login", "access"}, {"message", "sms", "whatsapp"}]          # used for one another in everyday words
_SYMPTOMS = {"missing", "blank", "slow", "crash", "late", "early"}


def described(report: str) -> str:
    """The part of what people wrote that says what their report is about."""
    out = []
    for sentence in _SENTENCE.split(_GREETS.sub(" ", report)):
        if _NOT_SURE.search(sentence) or _ASKS_BACK.match(sentence):
            continue
        denied = False
        for clause in _CLAUSE.split(sentence):
            if cut := _DENIES.search(clause) or _EXCLUDED.search(clause):
                out.append(clause[:cut.start()])
                denied = True
            elif _FINE.search(clause) and not _NEGATED_FINE.search(clause) or denied and not re.search(r"\b(?:is|are|was|were|has|have|shows?|does|do|i|we|it)\b", clause, re.I):
                continue
            else:
                out.append(clause)
                denied = False
    return "\n".join(out)


def _told(claimed: set[str], told: set[str]) -> bool:
    """Did they name these things? A symptom may be put in other words, as long as the thing it happens to is theirs."""
    subjects = claimed - _SYMPTOMS or claimed
    return bool(subjects) and all(w in told or any(w in group and group & told for group in _ONE_THING) for w in subjects)


def _clauses(sentence: str) -> list[tuple[str, bool]]:
    """The clauses, and for each one whether it says nothing about a difference. A part of a list belongs to its neighbour: in "the export
    and the login are the same in both" neither part is a difference, and in "I looked for an hour and covered December" neither is."""
    parts, start = [], 0
    for m in [*_CLAUSE.finditer(sentence), None]:
        parts.append((sentence[start:m.start() if m else len(sentence)], (m.group().strip().lower() if m else "") in ("and", ",")))
        start = m.end() if m else start
    empty = [bool(_HEDGE.search(c) or _SAME.search(c) or _WORK.search(c) or _NOT_INVOLVED.search(c)) for c, _ in parts]
    own_side = [bool(_OTHER_SIDE.search(c) or _THIS_SIDE.search(c)) for c, _ in parts]
    for order in (range(1, len(parts)), range(len(parts) - 2, -1, -1)):       # forwards, then backwards
        for i in order:
            neighbour = i - 1 if order.step > 0 else i + 1
            if empty[neighbour] and not own_side[i] and parts[min(i, neighbour)][1]:
                empty[i] = True
    return [(c, e) for (c, _), e in zip(parts, empty)]


def assess(reason: str, this_report: str, other_report: str) -> Verdict:
    """`this_report` and `other_report`: what people wrote in the two cases. What the agent wrote there is no evidence."""
    here, there, told = _read(this_report), _read(other_report), _read(described(this_report))
    common = here.words & there.words
    mine, theirs = _Said(set(), set()), _Said(set(), set())   # what the reason says about each side
    really_another = False
    for sentence in _SENTENCE.split(_REFS.sub(" ", reason)):
        sentence = _FOUND_THAT.sub("", sentence)
        if _UNKNOWN.search(sentence):
            continue
        side = mine
        for clause, says_nothing in _clauses(sentence):
            other, this = _OTHER_SIDE.search(clause), _THIS_SIDE.search(clause)
            side = theirs if other and not (this and this.start() < other.start()) else mine if this else side
            another = next((next(filter(None, m.groups())) for m in _ANOTHER.finditer(clause)), None)
            if another and not _HEDGE.search(clause) and _really_another(another, here, there):
                really_another = True
            if says_nothing:
                continue
            cut = _EXCLUDED.search(clause)
            positive, excluded = (clause[:cut.start()], clause[cut.end():]) if cut else (clause, "")
            if gap := _ABSENT.search(positive):   # "no export file is involved": only the person's own words can say that something is absent
                absent = _read(positive[gap.end():])
                positive = positive[:gap.start()] + " " + " ".join(absent.words & (here.words - there.words))
            for target, part in ((side, positive), (theirs if side is mine else mine, excluded)):
                said = _read(part)
                target.words |= said.words
                target.values |= said.values
    # a word for this case that only the OTHER report has speaks against the reason, and one that both have says nothing
    mine.words -= common | (there.words - here.words)
    values = {v for v in mine.values if not _shared(v, there)}
    concrete = {w for w in mine.words if w in _THINGS or w in here.words and w not in _KINDS}
    contrast = {w for w in mine.words if w in _CANON.values()} - theirs.words and {w for w in theirs.words if w in _CANON.values()} - mine.words
    differs = bool(values or concrete - theirs.words or contrast or really_another)
    things = {w for w in concrete - theirs.words if w in _THINGS}
    if values or things:
        supported = all(_shared(v, told) for v in values) and (not things or _told(things, told.words))
    elif words := concrete - theirs.words:
        supported = words <= told.words
    else:
        supported = really_another and bool(_periods(told) or told.values or told.words & {"bnpl", "pl", "cc", "upi", "cash", "nach"}) or \
            bool(({w for w in mine.words if w in _CANON.values()} - theirs.words) & (told.words | {v[0] for v in told.values}))   # "December" tells of a month
    return Verdict(differs, differs and supported)
