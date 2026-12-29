"""When does a stakeholder's message count as agreement?

An agreed decision is locked, so recording one that nobody agreed to is expensive: a live run stored "all portfolios
(PL, BNPL, CC)" as agreed by a person whose answer about portfolios was "I don't know". Sharing words is not proof either:
"I confirm we should not export customer records" contains every word of "Export customer records". The rules, in order:

  1. The cited message must be written by that person, in this case (checked by the caller).
  2. Doubt and refusal are not consent: "I don't know", "maybe", "I don't agree" can never lock anything.
  3. It must be THEIR confirmation ("agreed: ...", "yes, ...", "I confirm that ..."), not only a wish ("we need ..."), a
     question, or a report of what somebody else confirmed.
  4. What is recorded must be what they said: the same meaningful words in the same order. Only grammar words (articles,
     "should", "is", pronouns) may differ. Negations, exclusions, limits, recipients, conditions and amounts are all
     meaningful words, so losing, adding or swapping one is never "close enough".
  5. A short "yes" borrows the words of the question it answers, so there must be exactly one plain question, asked just
     before, to that person.
  6. Nothing else in the message, and nothing they wrote later, may limit or take back what is recorded.

Anything that fails is kept as PROPOSED, with the reason, and the person can confirm or reject the exact statement with one
click in the app. The check errs on the side of asking again: a missed "yes" costs one click, an invented one costs trust.
It does not try to understand paraphrases, because a wrong guess there is exactly the expensive mistake.
"""
import re

from resolver import db

_DOUBT = re.compile(r"\b(i do(n'?t| not) know|not sure|unsure|no idea|maybe|perhaps|possibly|might|not certain|not decided|undecided|"
                    r"need to (check|think|ask)|let me (check|think|ask|look)|get back to you|i guess|i suppose|probably|tentative(ly)?)\b", re.I)
_DENIAL = re.compile(r"\b(i|we)( really| still| just)? (do not|don'?t|did not|didn'?t|cannot|can'?t|will not|won'?t|never|have not|haven'?t|"
                     r"am not|are not|aren'?t) (yet )?(fully |really |able to |ready to |going to )?(agree\w*|confirm\w*|approv\w*)|"
                     r"\b(i|we) (disagree|reject|object|refuse)\b|\bnot (yet )?(agreed|confirmed|approved)\b|\bdisagreed?\b", re.I)
_CONDITIONAL = re.compile(r"\b(if|unless|provided|providing|as long as|subject to|once|after|until|depending|assuming|pending|only when)\b", re.I)

# "Yes", "agreed", "we have decided to", ... at the start of a sentence: the speaker's own confirmation.
_WORD = r"(?:yes|yep|yeah|yup|sure|absolutely|definitely|of course|ok(?:ay)?|correct|exactly|agreed|confirmed|approved|decided|final)"
_THAT = r"(?:(?:that|this|it)(?:'s| is) (?:all )?(?:right|correct|fine|final|decided|agreed|confirmed|ok(?:ay)?)|sounds good|looks good|go ahead(?: and\b)?)"
_WE = (r"(?:(?:i|we)(?: (?:have|do|can|hereby|also|both|all|now|fully|'ve))*(?:'ve)? (?:confirm(?:ed)?|agreed?|approved?|decided|signed off|finali[sz]ed)"
       r"(?: (?:that|to|on|with|as follows|it|this))?)")
_LEAD = re.compile(rf"^(?:[\W_]*(?:{_THAT}|{_WE}|{_WORD})(?![\w']))+[\s,:;.!–—-]*", re.I)
_POLITE = r"(?:please(?: do(?: it| that| so)?)?|thank(?:s| you)(?: (?:so much|a lot))?|hi|hello|team|great|perfect)"
_BARE = re.compile(rf"^(?:[\W_]*(?:{_THAT}|{_WE}|{_WORD}|{_POLITE})(?![\w']))+[\W_]*$", re.I)

# Grammar words: dropping or adding them does not change what was decided.
_GRAMMAR = set("a an the and also so then that this these those it its is are be been being am was were i we you they he she us me our my "
               "your their his her should shall must will need needs want wants do does did have has had in on at of there please "
               "include includes included including cover covers covered covering thank thanks hi hello".split())
# Words that limit, reverse or qualify. Anywhere else in the message, they can change the sentence that was recorded.
_LIMITS = set("not no never none nobody nothing neither nor without except excluding exclude excludes excluded but however although though "
              "only just unless if until till once provided providing assuming depending pending or either instead rather actually wait "
              "stop first yet still otherwise maximum minimum max min limit limited correction sorry meant change changed cancel".split())
_POINTS_BACK = set("it that this them those these one ones same former latter".split())
_NEGATIVE_STEM = re.compile(r"^(exclu|except|exempt|ban|block|stop|prohibit|prevent|restrict|remov|disabl|delet|cancel|reject|refus|"
                            r"avoid|forbid|disallow|skip|omit|paus|drop|limit|non)")
_NUMBER_WORDS = set("one two three four five six seven eight nine ten eleven twelve twenty thirty forty fifty sixty ninety hundred thousand "
                    "lakh crore half double twice".split())
_SAME = {"every": "all", "each": "all", "never": "not", "no": "not"}
_TOKEN = re.compile(r"[₹$€£<>≤≥]|\d[\d:.,]*[a-z]*[+%]?|[^\W\d_]+")
_CODE = re.compile(r"\b(?:[A-Z]{2,}\d*|\d[\d:.,]*[+%]?)")
_INFINITIVE_AFTER = set("need needs want wants have has ought going like decided agree agreed plan".split())
_ASKS = re.compile(r"^[\W_]*(?:(?:so|and|just to confirm|to confirm|quick check|one question)\b[\s,:-]*)?"
                   r"((?:can|could|would|will|do) you (?:please )?(?:confirm|agree|approve)|please confirm|(?:do|can) (?:i|we) (?:take it|assume)|"
                   r"(?:is it|is this|am i) (?:correct|right|confirmed|agreed|fine|ok(?:ay)?))(?: that| to| if| whether| with)?\b[\s,:]*", re.I)
_MODAL = re.compile(r"^[\W_]*(?:(?:so|and|also|then)\b[\s,]*)?(?:should|shall|can|could|may|do|does|would|will|is|are)\b(?: (?:i|we|you|it) (?:want|need|like)(?: to)?)?", re.I)
_OPEN_QUESTION = re.compile(r"\b(what|which|when|where|who|whom|whose|why|how)\b", re.I)
# Who is speaking, written next to a confirmation: "agreed from my side", "confirmed by me as the head of collections".
# Only the speaker themself ("my", "me", "our", "us") or their own role; "agreed by Neha" names someone else and is not skipped.
_SPEAKER = re.compile(r"^(?:(?:from|on|for) (?:my|our) (?:side|end|part)|(?:by|from) (?:me|us)|as (?:the |a |an )?(?:[a-z-]+ ){0,3}?"
                      r"(?:owner|head|lead|manager|controller|officer|approver|sponsor|director|requester)"
                      r"(?: (?:of|for) (?:the )?(?:[a-z-]+ ){0,3}[a-z-]+)?)(?![\w'])[\s,:;.!–—-]*", re.I)
_POINTERS = {"above", "same"}       # "I agree with the above": besides "that", "this" and "it", which are grammar words


def _plain(text: str) -> str:
    """Lower-case text with every spelling of a negation written as 'not'."""
    text = (text or "").replace("’", "'").replace("‘", "'").lower()
    text = re.sub(r"\bcannot\b", "can not", text)
    return re.sub(r"\b(do|does|did|is|are|was|were|should|would|could|ca|wo|must|need|have|has|had)n'?t\b", r"\1 not", text)


def _stem(w: str) -> str:
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    else:
        for suffix in ("ings", "ing", "ed", "es", "s"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 3 and not w.endswith("ss"):
                w = w[: -len(suffix)]
                break
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiou":
        w = w[:-1]
    return w[:-1] if len(w) > 3 and w.endswith("e") else w


def _tokens(text: str) -> list[str]:
    """The meaningful words of a text, in order."""
    out, before = [], ""
    for w in _TOKEN.findall(_plain(text)):
        if w[0].isdigit():
            w = re.sub(r"[.,:]+(?=[+%]?$)", "", w).replace(",", "")
            out.append(w)
        elif w == "to" and (not before or before in _INFINITIVE_AFTER):
            pass
        elif w not in _GRAMMAR and not (w == "would" or w == "like" and before == "would"):
            out.append(_SAME.get(w) or _stem(w))
        elif w == "would":
            pass
        before = w
    return out


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+|;\s*", text or "") if re.search(r"\w", p)]


def _limited(text: str) -> bool:
    words = set(re.findall(r"[\w']+", _plain(text)))
    return bool(words & _LIMITS) or bool(re.search(r"\d", text)) or any(_NEGATIVE_STEM.match(w) for w in words)


def _after_lead(part: str) -> str | None:
    """What follows the speaker's own confirmation at the start of `part` ("That is agreed from my side ..."), or None.
    Words that only say who is speaking are skipped, unless they carry a limit ("as the owner of PL only")."""
    lead = _LEAD.match(part)
    if not lead:
        return None
    rest = part[lead.end():]
    while (m := _SPEAKER.match(rest)) and not _limited(m.group()):
        rest = rest[m.end():]
    return rest


def _confirms_back(part: str) -> bool:
    """A sentence that does nothing but confirm what was just said: "That is agreed from my side.", "I agree with the above."
    It can only point back to the sentence right before it; anything it adds ("but only for the pilot") makes it more than that."""
    rest = _after_lead(part)
    return rest is not None and "?" not in part and not set(_tokens(rest)) - _POINTERS


def _passive(a: str, b: str, ta: list[str], tb: list[str]) -> bool:
    """'Customer records should be exported' says the same as 'Export customer records'. Nothing else may be reordered."""
    for text, x, y in ((a, ta, tb), (b, tb, ta)):
        if re.search(r"\b(is|are|be|been|being)\b", _plain(text)) and not re.search(r"\bby\b", _plain(text)):
            for n in (1, 2):
                tail = x[-n:]
                if len(x) > n and tail + x[:-n] == y and (n == 1 or tail[0] == "not") and not set(x[:-n]) & _LIMITS:
                    return True
    return False


def _names_its_subject(said: str, ts: list[str], tw: list[str]) -> bool:
    """'Summaries must be in English and Hindi' supports 'English and Hindi': only the subject is left out."""
    lead = ts[: len(ts) - len(tw)]
    if not tw or not lead or ts[len(lead):] != tw:
        return False
    if any(t in _LIMITS or t[0].isdigit() or _NEGATIVE_STEM.match(t) for t in lead):
        return False
    text = _plain(said)
    for m in re.finditer(r"\b(?:is|are|be|covers?|includes?)\b|:", text):
        if _tokens(text[: m.start()]) == lead and _tokens(text[m.end():]) == tw:
            return True
        listed = _tokens(text[m.end():])         # "cover all three portfolios: A, B and C" names the list, then lists it
        if m.group() == ":" and listed == tw:
            return not set(lead) & _LIMITS
    return not set(lead) & _NUMBER_WORDS and _tokens(re.split(r"\b(?:is|are|be|covers?|includes?)\b", text)[-1]) == tw


def _same(said: str, statement: str) -> str:
    """'' when the statement is what was said, otherwise what differs."""
    ts, tw = _tokens(said), _tokens(statement)
    if not tw:
        return "the statement does not say what was decided"
    if ts == tw or _passive(said, statement, ts, tw) or _names_its_subject(said, ts, tw):
        return ""
    added, lost = [t for t in tw if t not in ts], [t for t in ts if t not in tw]
    if "not" in added:
        return "the statement says 'not' and their message does not"
    if "not" in lost:
        return "their message says 'not' and the statement does not"
    if added:
        return f"the statement goes beyond their words ({', '.join(added[:6])})"
    if lost:
        return f"the statement leaves out part of what they said ({', '.join(lost[:6])})"
    return "the statement puts their words in a different order, which can change the meaning"


def _question(asked: str) -> tuple[str, str]:
    """(the one proposal a plain 'yes' accepts, why there is none)."""
    asks = [s for s in _sentences(asked) if s.rstrip(" *_\"')").endswith("?") or re.match(r"^[\W_]*please confirm\b", s, re.I)]
    if not asks:
        return "", "their 'yes' does not follow a question"
    if len(asks) > 1:
        return "", "several questions were asked, so it is not clear which one their 'yes' answers"
    explicit = _ASKS.match(asks[0])
    body = asks[0][explicit.end():] if explicit else _MODAL.sub("", asks[0], count=1)
    if "or" in _tokens(body) or _OPEN_QUESTION.match(re.sub(r"^\W+", "", asks[0])):
        return "", "the question offered a choice, so a 'yes' does not say which option"
    if not explicit and "not" in _tokens(asks[0]):
        return "", "the question was asked in the negative, so a 'yes' can mean either"
    return body, ""


def assess(message: str, statement: str, asked_before: str = "") -> tuple[bool, str]:
    """(does this message lock the statement?, why not). `asked_before` is the question it may be answering."""
    message = (message or "").replace("’", "'").replace("‘", "'")
    if _DENIAL.search(message):
        return False, "their message declines or withholds agreement"
    if _DOUBT.search(message):
        return False, "their message expresses doubt"
    parts = _sentences(message)
    if not any(_LEAD.match(p) for p in parts):
        return False, "their message asks for something but does not confirm a decision"
    if _CONDITIONAL.search(message) and not _CONDITIONAL.search(statement):
        return False, "their agreement has a condition that the recorded statement leaves out"
    if _BARE.match(message):
        if message.rstrip().endswith("?"):
            return False, "their message asks a question and does not confirm a decision"
        said, why = _question(asked_before)
        if why:
            return False, why
        problem = _same(said, statement)
        return (False, f"their 'yes' answered a different question: {problem}") if problem else (True, "")

    known = {t.rstrip("+%") for t in _tokens(message)} | {_stem(t) for t in _tokens(message)}
    added = [w for w in _CODE.findall(statement) if _stem(w.lower().replace(",", "").rstrip("+%.:")) not in known]
    if added:
        return False, f"they did not mention {', '.join(sorted(set(added))[:6])}"
    whole = _LEAD.sub("", message, count=1)
    if _LEAD.match(message) and "?" not in message and not _same(whole, statement):
        return True, ""
    best = ""
    for i, part in enumerate(parts):
        lead = _LEAD.match(part)
        beside = any(0 <= j < len(parts) and _BARE.match(parts[j]) and _LEAD.match(parts[j]) for j in (i - 1, i + 1)) \
            or i + 1 < len(parts) and _confirms_back(parts[i + 1])
        problem = _same(part[lead.end():] if lead else part, statement)
        if problem:
            if len(set(_tokens(part)) & set(_tokens(statement))) and (not best or "not" in problem.split("'")):
                best = problem
            continue
        if part.endswith("?"):
            best = "their message asks a question and does not confirm a decision"
            continue
        if not lead and not beside:
            best = "their message asks for something but does not confirm this decision"
            continue
        for other in parts[:i] + parts[i + 1:]:
            words = set(re.findall(r"[\w']+", _plain(other)))
            if not _BARE.match(other) and not _confirms_back(other) and (words & (_LIMITS | _POINTS_BACK) or re.search(r"\d", other)
                                           or any(_NEGATIVE_STEM.match(w) for w in words)
                                           or set(_tokens(other)) & set(_tokens(statement))):
                return False, "another part of their message may limit or change it: \"" + other[:120] + "\""
        return True, ""
    return False, best or f"the statement goes beyond their words ({', '.join(t for t in _tokens(statement) if t not in _tokens(message))[:120]})"


def judge(case_id: int, message: dict, statement: str, topic: str = "") -> tuple[bool, str]:
    """assess() plus what happened around the message: whom the question was for, and what the person said afterwards."""
    talk = db.q("SELECT id, author_type, author_id, content FROM messages WHERE case_id=? AND author_type IN ('user','agent') "
                "ORDER BY id", (case_id,))
    before = [m for m in talk if m["id"] < message["id"]]
    asked, person = "", message["author_id"]
    if _BARE.match((message["content"] or "").replace("’", "'")) and before:
        if before[-1]["author_type"] != "agent":
            return False, "another message came between the question and their 'yes', so it is not clear what it answers"
        asked = before[-1]["content"]
        for u in db.q("SELECT id, name FROM users WHERE id<>?", (person,)):
            first = re.escape(u["name"].split()[0])
            if re.search(rf"(?:^|[.!?\n]\s*)[\W_]*(?:(?:hi|hello|dear)\s+)?@?{first}\b\W*[,:]|@(?:{first}|{re.escape(u['id'])})\b|,\s*{first}\s*\?",
                         asked, re.I):
                return False, f"the question was addressed to {u['name']}, not to them"
    ok, why = assess(message["content"], statement, asked)
    if not ok:
        return ok, why
    for m in talk:
        if m["id"] > message["id"] and m["author_id"] == person and m["author_type"] == "user" and _takes_back(m["content"], statement):
            return False, f"a later message from them (msg #{m['id']}) may change it"
    if db.q1("SELECT 1 FROM decisions WHERE case_id=? AND topic=? AND source_user=? AND status='rejected' AND statement=? AND updated_at > "
             "(SELECT created_at FROM messages WHERE id=?)", (case_id, topic, person, statement, message["id"])):
        return False, "they rejected this decision in the app after writing that message"
    return True, ""


def _takes_back(later: str, statement: str) -> bool:
    """Could a later message from the same person change this statement? Only then is it asked again."""
    want = set(_tokens(statement))
    for s in _sentences(later):
        words, told = set(re.findall(r"[\w']+", _plain(s))), set(_tokens(s))
        limits = words & _LIMITS or any(_NEGATIVE_STEM.match(w) for w in words) or _DOUBT.search(s) or _DENIAL.search(s)
        if limits and (told & want or words & _POINTS_BACK or len(told - _LIMITS) <= 1):
            return bool(_same(_LEAD.sub("", s, count=1), statement))
    return False


def quote(message: str, statement: str) -> str:
    """The sentence of the message that best matches the statement, kept word for word."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", message) if p.strip()] or [message.strip()]
    want = set(_tokens(statement))
    return max(parts, key=lambda p: (len(set(_tokens(p)) & want), -len(p)))[:300]
