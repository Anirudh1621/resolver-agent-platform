"""When is a requester's case solved? Only when they say so, about the answer they were given.

There are two ways to confirm, and both end in `complete()`:

  * The button "Yes, it's solved". This is the explicit control and always works while an answer is waiting.
  * A message. The agent may cite it, but whether it is a confirmation is decided here and not by the model. It used to be
    enough that the requester had written something, so "No, keep this open" or a "yes" they had taken back could be cited.

Reading a message is deliberately narrow. It is not searched for good or bad words. The whole message has to be understood:
it is split into short statements, and each one must be a plain confirmation ("yes", "it works now", "the export solved my
problem") or harmless beside one ("thanks", "I checked it"). One statement that does not fit, a question, or a condition is
enough to leave the case open, because a missed "yes" costs one click and an invented one costs trust. In detail:

  1. Written by the requester, after they were asked, and nothing they wrote later may say something else.
  2. "It works" and a bare "yes" take their meaning from the question before them, so that question must be this one.
  3. A thing they name must be the thing they reported ("the numbers match now"), and not one part of several. What solved
     the problem must be the answer they were given, not something else they did.

What they confirm is saved when they are asked (`delivery.proposal`): the answer in words and the repair it rests on. That
text becomes the resolution, the timeline entry and the knowledge entry. If the answer or the repair changes, they are asked
again. The check and all updates are one transaction, so a refused try leaves nothing behind.
"""
import hashlib
import json
import re

from resolver import auth, db, delivery, knowledge
from resolver.decisions import _GRAMMAR, _LIMITS, _NEGATIVE_STEM, _OPEN_QUESTION, _plain, _sentences, _stem

MAX_LENGTH = 600          # a longer message says more than "it is solved"
MAX_ANSWER = 1500         # of the preview for older pages. What is confirmed and recorded is always the complete answer
NO_ANSWER = "Confirmed solved by the requester."
BUTTON = "\"Yes, it's solved\""


class NotConfirmed(Exception):
    """The case stays open. The text says why, for the person or the agent who tried."""


def requester_owned(case: dict) -> bool:
    """Cases raised by a business requester must be confirmed by them (or closed by staff with a reason)."""
    requester = auth.get_user(case["requester_id"])
    return bool(requester and not auth.staff(requester))


def settled(case: dict) -> str | None:
    """Why the agent may not go on with a case that its requester confirmed as solved, or None. They may have pressed the button
    while the agent was still working, and unfinished work must not take that back."""
    if case["status"] == "resolved" and case["confirmed_by"]:
        return ("the requester has already confirmed that the problem is solved, so this case is finished. Only if they report it again: "
                "set 'reopened' first, with what they said as the reason")
    return None


# ------------------------------------------------------------------ what is being confirmed

def asked(case_id: int, before: int | None = None) -> dict:
    """The answer that is waiting for a confirmation: {request, after, at, text, preview, pr, work, version}. `version` names exactly
    this answer, so a page that still shows an older one cannot confirm the new one. `before`: a message that replies to it.
    Text and version belong together: whoever shows them must take both from one call."""
    entry = db.q1("SELECT id, ts, details FROM audit_log WHERE case_id=? AND action='case.status' AND "
                  "json_extract(details, '$.to')='awaiting_validation' ORDER BY id DESC", (case_id,)) or {"id": 0, "ts": "", "details": {}}
    details = entry["details"]
    what = details.get("proposal") or delivery.proposal(case_id, db.get_case(case_id)["resolution"])  # asked by an older version
    text = preview = what["text"]
    if not text:  # the agent gave its answer only in the conversation
        reply = db.q1("SELECT content FROM messages WHERE case_id=? AND author_type='agent' AND id>? AND id<? ORDER BY id DESC",
                      (case_id, details.get("last_message_id") or 0, before or 1 << 62))
        text = reply["content"].strip() if reply else ""
        preview = text if len(text) <= MAX_ANSWER else text[:MAX_ANSWER - 2] + " …"
    version = hashlib.sha256(json.dumps([entry["id"], text, what["pr"], what["work"]]).encode()).hexdigest()[:12]
    return {"request": entry["id"], "after": details.get("last_message_id"), "at": entry["ts"], "text": text, "preview": preview,
            "pr": what["pr"], "work": what["work"], "version": version, "proposal": what}


# ------------------------------------------------------------------ reading a message

_ADV = r"(?:now|again|finally|fully|completely|perfectly|correctly|properly|fine|well|exactly|as expected)"
_YES = r"(?:yes|yep|yeah|yup|confirmed(?: that)?|i (?:can |hereby )?confirm(?: that| it| this)?)"
_POLITE = (r"(?:(?:many |big )?thanks|thank you|thx)(?: (?:so much|very much|a lot|again|all|everyone|team|resolver))*"
           r"(?: for (?:the|your) (?:quick |great )?(?:help|support|work))?|great(?: work)?|perfect|excellent|wonderful|awesome|brilliant|"
           r"nice(?: work)?|good (?:job|work)|well done|(?:hi|hello|hey)(?: (?:all|everyone|team|resolver))?")
_NAMED = r"(?:all )?(?:(?:the|my|our|these|those|this|that) )?(?P<%s>\w+(?: \w+){0,4}?)"
_PROBLEM = r"(?:problem|issue|error|bug)s?"
_CHECKED = (rf"i (?:have )?(?:just |now |also |already )*(?:re)?(?:checked|tested|verified|tried|compared)(?: (?:it|this|that|them|everything|{_NAMED % 'thing'}))??"
            r"(?: (?:myself|again|now|today|twice|just now))*")
_CASE = r"(?:it|this|(?:the|this|my) (?:case|ticket|request))"  # wanting it closed is no confirmation, but it takes none back either
_CLOSE = rf"(?:please |now |you can |we can )*close {_CASE}(?: now)?|{_CASE} can (?:now )?be closed(?: now)?"
_ALLOWED = "👍🙂😊😀😃🎉✅🙏"
_THINGS = {_stem(w) for w in "number figure total amount value result data count".split()}
_ANSWERS = {_stem(w) for w in "answer explanation solution workaround change update suggestion help information info instruction step".split()}
# Words that never belong to the name of a thing, although the requester may have used them in their report: they would
# say "some of it", "sometimes", "it might" or "the wrong one".
_VAGUE = set("some most many much more less few half part other another first second last next old new previous same different which what "
             "who when where how why for from with of by if as than about after before since during while because yesterday today tomorrow "
             "earlier later soon once twice always often seldom sometimes usually occasionally almost kinda sorta quite rather somewhat maybe perhaps ever "
             "hope think guess assume believe pretend suppose wish seem look appear say said claim may might could would can cannot "
             "wrong incorrect missing broken false bad worse fail error problem issue mistake "
             "isn aren wasn weren doesn didn don won wouldn shouldn couldn hasn haven hadn ain t s".split())
_ADVERB = re.compile(r"(?!daily$|weekly$|monthly$|yearly$|hourly$|quarterly$)\w+ly$")
_MORE_THAN_ONE = re.compile(r"\b(also|additionally|another|second|secondly|besides|both|as well|in addition)\b")


def _patterns(question: bool) -> list[tuple[str, re.Pattern]]:
    """The statements that count, by kind. In a question the verb has its base form and "is" stands in front."""
    adv = rf"(?:{_ADV}|for you|on your (?:side|end)|at your end)" if question else _ADV
    be = r"(?:(?:is|are|has been|have been|is been|been) )" + ("?" if question else "")
    done = r"(?:solved|fixed|resolved|corrected|sorted(?: out)?)"
    right = rf"(?:{done}|working|correct|accurate|right)"
    works = r"(?:works?|worked|adds? up)"
    match = rf"(?:match(?:es|ed)?|agrees?)(?: with)?(?: {_NAMED % 'other'})??"
    shows = rf"(?:shows?|displays?|gives?|has|have) (?:the |a )?(?:correct|right|expected) {_NAMED % 'other'}"
    did = r"(?:solves?|solved|fix(?:es|ed)?|resolves?|resolved|sorted(?: out)?|answers?|answered)"
    mine = r"(?:(?:the|my|our|this%s) )?(?:original |whole |entire )?" % ("|your" if question else "")
    a, z = rf"(?:{adv} )*", rf"(?: {adv})*"
    return [(kind, re.compile(rf"(?:{text})")) for kind, text in [
        ("problem", rf"{mine}{_PROBLEM} (?:(?:has|have) )?{be if question else be + '?'}{a}(?:{done}|gone(?: away)?){z}"),
        ("problem", rf"(?:everything|all)(?: of it)? (?:{be}{a}(?:{right}|fine|good)|{a}{works}|{a}{match}){z}"),
        ("problem", rf"(?:it|this|that|you|{_NAMED % 'means'}) (?:(?:have|has|just|{adv}) )*{did} {mine}{_PROBLEM}{z}"),
        ("answered", rf"(?:it|this|that|you|{_NAMED % 'means'}) (?:(?:have|has|just|{adv}) )*(?:answers?|answered) {mine}(?:question|request)s?{z}"),
        ("answered", rf"{mine}(?:question|request)s? {be}{a}(?:answered|{done}){z}"),
        ("it", rf"it (?:{be}{a}(?:{done}|working)|{a}{match}|{a}{works}){z}"),
        ("it", rf"(?:this|that) (?:{be}{a}(?:{done}|working)|worked|{a}(?:{works}|{match}) (?:now|again)){z}"),  # "that works" can mean "I agree"
        ("it", rf"(?:it|this|that) {be}{a}(?:correct|accurate|right) (?:now|again){z}"),
        ("it", rf"(?:you|it|this|that) (?:(?:have|has|just|{adv}) )*{did} it{z}"),
        ("it", rf"(?:{a}(?:{done}|working|{works}){z}|(?:it is )?all good now)"),
        ("yes", r"(?:it|this|that) (?:is|does|did|has)(?: now)?"),
        ("thing", rf"{_NAMED % 'usable'} {a}{works}{z}"),
        ("thing", rf"{_NAMED % 'thing'} (?:{be}{a}{right}|{a}{match}){z}"),
        ("thing", rf"{_NAMED % 'thing'} {a}{shows}{z}"),
        ("thing", rf"i (?:can |now |finally )*(?:see|get|have) (?:the |a )?(?:correct|right|expected) {_NAMED % 'thing'}{z}"),
    ]]


_SAID, _ASKED = _patterns(False), _patterns(True)


class _Words:
    """The words this case may use for the thing that was reported and for the answer that was given."""

    def __init__(self, reported: str, answer: str, repaired: bool = True, names: tuple = ()):
        self.reported, repair = _plain(reported), {"fix", "repair"}
        self.own, self.answer = ({_stem(w) for w in re.findall(r"\w+", _plain(t))} - repair for t in (reported, answer))
        self.means = self.answer | _ANSWERS | (repair if repaired else set())  # nothing installed: "the fix" is not what they were given
        self.names = {n.lower() for n in names}

    def fits(self, role: str, named: str) -> bool:
        words = named.split()
        allowed = {"thing": self.own | _THINGS, "means": self.means, "usable": self.own | self.means | _THINGS,
                   "other": self.own | self.answer | _THINGS}[role]
        if any(_stem(w) not in allowed or {w, _stem(w)} & (_GRAMMAR | _VAGUE | _LIMITS) or _NEGATIVE_STEM.match(w) or _ADVERB.match(w)
               for w in words):
            return False
        return role not in ("thing", "usable") or not self._one_of_several(words)

    def _one_of_several(self, words: list[str]) -> bool:
        """They reported more than this ("the dashboard and the export"), so naming one thing leaves the rest open."""
        if _MORE_THAN_ONE.search(self.reported) and not all(_stem(w) in _THINGS for w in words):
            return True
        listed = re.findall(r"(?=\b(\w+)\s*(?:\band\b|\bor\b|[&/+]|,(?=\s*(?:the |my |our )?\w+\s*(?:,|\band\b|\bor\b)))\s*(?:the |my |our )?(\w+))", self.reported)
        return any((a in words) != (b in words) and not {a, b} & (_GRAMMAR | _VAGUE) for a, b in listed)


def _statements(text: str) -> list[str]:
    text = re.sub(f"[{_ALLOWED}\ufe0f]", " ", text.replace("’", "'").replace("‘", "'")).lower()
    text = re.sub(r"\b(it|that|this|everything|all|problem|issue)'s\b", r"\1 is", re.sub(r"'ve\b", " have", re.sub(r"'re\b", " are", text)))
    return [" ".join(p.split()) for p in re.split(r"[.!;:,\n\u2013\u2014]+|\s-+\s", text) if p.strip()]


def _kinds(statement: str, words: _Words, patterns: list) -> set[str] | None:
    """What one statement says: {'yes', 'problem', 'answered', 'it', 'thing'}, an empty set for a harmless one, None when it
    is not understood."""
    found = set()
    if lead := re.match(rf"{_YES}(?= |$)", statement):
        found, statement = {"yes"}, statement[lead.end():].strip()
    statement = re.sub(rf"^(?:{_POLITE}) (?=i |it |the |that |this |my |our |all |everything )", "", statement)
    statement = re.sub(rf" (?:{_POLITE})$", "", statement)
    greeting = statement.rsplit(" ", 1)
    if not statement or statement in words.names or re.fullmatch(_POLITE, statement) or re.fullmatch(_CLOSE, statement) or (
            len(greeting) == 2 and greeting[1] in words.names and re.fullmatch(_POLITE, greeting[0])):
        return found
    for kind, pattern in [("", re.compile(_CHECKED)), *patterns]:
        m = pattern.fullmatch(statement)
        if m and all(words.fits(role, named) for role, named in m.groupdict().items() if named):
            return found | ({kind} if kind else set())
    parts = statement.split(" and ")
    if len(parts) > 1 and None not in (read := [_kinds(p, words, patterns) for p in parts]):
        return found.union(*read)
    return None


def _read(text: str, words: _Words) -> tuple[set[str] | None, str]:
    """(what the whole message says, the part that was not understood)."""
    if "?" in text:
        return None, "it asks a question"
    if len(text) > MAX_LENGTH:
        return None, "it is too long to be a plain confirmation"
    found = set()
    for s in _statements(text):
        kinds = _kinds(s, words, _SAID)
        if kinds is None:
            return None, f"\"{s[:80]}\" is not a clear confirmation"
        found |= kinds
    return found, ""


def _questions(texts: list[str]) -> list[str]:
    found = [re.sub(r"[*_`#>]", "", s).strip() for t in texts for s in _sentences(t)]
    return [s for s in found if s.endswith("?") or re.search(r"\b(confirm|let (me|us) know|tell (me|us))\b", s, re.I)]


_PLEASE_CONFIRM = re.compile(r"(?:(?:so|and|now|please|kindly) )*(?:(?:can|could|would|will) you )?(?:please |kindly )?(?:(?:re)?(?:check|open|reload|"
                             r"refresh|try|look at)(?: \w+){0,6} and )?(?:please )?(?:confirm|tell (?:me|us)|let (?:me|us) know)(?: that| if| whether)? ")


def _asks_if_solved(question: str, words: _Words) -> bool:
    """'Did this solve your problem?', 'Please check it and confirm that the numbers match now.' But not 'Shall I check whether it
    works now?': a "yes" to that is an instruction."""
    text = " ".join(s for s in _statements(question.rstrip("? ")) if s not in words.names)
    if request := _PLEASE_CONFIRM.match(text):
        text = text[request.end():]
    return bool(_kinds(re.sub(r"^(?:(?:so|and|now) )*(?:does|did|do|is|are|has|have) ", "", text), words, _ASKED))


def assess(message: str, words: _Words, before: list[str] = (), first_reply: bool = True, repaired: bool = False,
           older: list[str] = ()) -> tuple[bool, str]:
    """(does this message confirm that the problem is solved?, why not). `before`: what others wrote just before it, since the
    requester was asked. `older`: the same, from before that. A question there cannot be about the answer that waits now."""
    found, why = _read(message, words)
    if found is None:
        return False, why
    if found & {"problem", "thing"} or ("answered" in found and first_reply and not repaired):
        return True, ""
    questions = _questions(before)
    other = _questions(older) + [q for q in questions if not _asks_if_solved(q, words)]
    if "it" in found:
        other = [q for q in other if q.endswith("?") and not _OPEN_QUESTION.match(q)]
        return (False, f"it may answer another question (\"{other[-1][:80]}\")") if other else (True, "")
    if "yes" in found:  # with nothing in between, it answers the question the page asks: "Did this solve your problem?"
        if other or ((before or older) and not questions):
            return False, "their \"yes\" does not clearly answer whether the problem is solved"
        return True, ""
    return False, "it does not say that the problem is solved"


def judge(case: dict, request: dict, message: dict) -> tuple[bool, str]:
    """assess() plus what happened around the message: the question before it, and what the requester wrote later."""
    talk = db.q("SELECT id, author_type, author_id, content FROM messages WHERE case_id=? AND author_type IN ('user','agent') ORDER BY id",
                (case["id"],))
    me = case["requester_id"]
    own = lambda m: m["author_type"] == "user" and m["author_id"] == me  # noqa: E731
    after = request["after"] or 0
    names = [n for u in db.q("SELECT name FROM users") for n in (u["name"], u["name"].split()[0])]
    words = _Words("\n".join([case["description"]] + [m["content"] for m in talk if own(m) and m["id"] <= after]), request["text"],
                   request["pr"] is not None or not request["work"]["attempt"], tuple(names))
    earlier = [m for m in talk if m["id"] < message["id"]]
    while earlier and own(earlier[-1]):
        earlier.pop()
    block = []  # everything others wrote since the requester's message before that
    while earlier and not own(earlier[-1]):
        block.insert(0, earlier.pop())
    first = not any(own(m) and after < m["id"] < message["id"] for m in talk)
    ok, why = assess(message["content"], words, [m["content"] for m in block if m["id"] > after], first, request["pr"] is not None,
                     [m["content"] for m in block if m["id"] <= after])
    if not ok:
        return ok, why
    for m in talk:
        if own(m) and m["id"] > message["id"] and _read(m["content"], words)[0] is None:
            return False, f"they wrote something else after it (msg #{m['id']})"
    return True, ""


# ------------------------------------------------------------------ recording it

def _cited(case: dict, request: dict, message_id: int | None) -> dict:
    """The message the agent cites, if it is the requester's own confirmation of this answer."""
    who = case["requester_id"]
    if not request["request"]:
        raise NotConfirmed("a requester's case is resolved only after they confirm. Deliver the answer or fix, set "
                           "status 'awaiting_validation' and ask them to confirm it solved their problem.")
    if message_id is None:
        raise NotConfirmed(f"{who} has not confirmed. Wait for their reply (they can also press {BUTTON} in the app), then pass "
                           f"confirmation_message_id = their confirming message.")
    msg = db.q1("SELECT * FROM messages WHERE id=? AND case_id=? AND author_type='user'", (message_id, case["id"]))
    later = msg and (msg["id"] > request["after"] if request["after"] is not None else msg["created_at"] > request["at"])
    if not msg or msg["author_id"] != who or not later:
        raise NotConfirmed(f"msg #{message_id} is not a message from {who} sent after the case reached awaiting_validation with this "
                           f"answer. Only their own later confirmation counts.")
    if (saw := msg["meta"].get("answer_shown")) is not None and saw != request["version"]:  # None: it was not sent from a page
        raise NotConfirmed(f"msg #{message_id} came from a page that did not show the current answer yet, so it may be about something "
                           f"else. The case stays open. Say what the answer is and ask them to press {BUTTON} if it solved the problem.")
    ok, why = judge(case, request, msg)
    if not ok:
        raise NotConfirmed(f"msg #{message_id} is not a clear confirmation: {why}. The case stays open. If they say that it is not "
                           f"solved, set 'reopened' and work on it. If they asked something, answer it. Otherwise ask them to press {BUTTON}.")
    return msg


def same(a: str, b: str) -> bool:
    return " ".join(a.lower().split()).rstrip(".") == " ".join(b.lower().split()).rstrip(".")


def _only_answer(case_id: int) -> bool:
    """There was one request only, and its answer was saved with it. Then even a click that does not name an answer is clear."""
    history = db.q1("SELECT COUNT(*) AS n, MAX(json_extract(details, '$.proposal.text')) AS answer FROM audit_log WHERE case_id=? AND "
                    "action='case.status' AND json_extract(details, '$.to')='awaiting_validation'", (case_id,))
    return history["n"] == 1 and bool(history["answer"])


def complete(case_id: int, user: dict, *, by_agent: bool = False, message_id: int | None = None, comment: str = "", version: str | None = None,
             new_answer: str | None = None, reason: str = "confirmed by the requester", turn_id: str | None = None) -> str:
    """Resolve a case on its requester's confirmation: by the button, or by a message the agent cites. Returns the resolution,
    which is the answer they confirmed. Raises NotConfirmed, and then nothing has changed. `version`: the answer their page
    showed, "" if the page or program did not say, None if the call does not come from one."""
    with db.tx():  # the state that is checked is the state that gets resolved
        case = db.get_case(case_id)
        if by_agent and (why := settled(case)):
            raise NotConfirmed(why)
        if case["status"] != "awaiting_validation":
            raise NotConfirmed(f"a requester's case is resolved only after they confirm. Deliver the answer or fix, set status "
                               f"'awaiting_validation' and ask them to confirm it solved their problem (it is {case['status']})." if by_agent
                               else f"there is nothing to confirm: the case is {case['status'].replace('_', ' ')}")
        if waiting := delivery.blockers(case_id):
            raise NotConfirmed("cannot resolve yet: " + "; ".join(waiting))
        request = asked(case_id, before=message_id)
        if request["work"] != delivery.newest_work(case_id):
            raise NotConfirmed("the repair changed after the requester was asked. Ask them again.")
        if version == "" and not _only_answer(case_id):
            raise NotConfirmed("it is not clear which answer you saw. Please refresh this case and confirm the current answer.")
        if version and version != request["version"]:
            raise NotConfirmed("the answer has changed since this page was loaded. Please read the new one first.")
        if new_answer and not any(same(new_answer, t) for t in (request["text"], request["proposal"].get("instead") or "")):
            raise NotConfirmed("that is not the answer the requester was asked about. For another answer, set 'awaiting_validation' with it "
                               "and ask them to confirm that one.")
        msg = _cited(case, request, message_id) if by_agent else None
        text = request["text"] or (f"Confirmed solved by the requester: \"{msg['content'].strip()}\"" if msg else NO_ANSWER)
        db.update_case(case_id, status="resolved", confirmed_at=db.now(), confirmed_by=user["id"], resolution=text)
        who = {"case_id": case_id, "turn_id": turn_id, "actor_type": "agent" if by_agent else "user", "actor_id": "agent" if by_agent else user["id"]}
        db.audit("case.confirmed", {"comment": comment, "answer": text, "pr": request["pr"], "request": request["request"],
                                    **({"message": msg["id"], "quote": msg["content"]} if msg else {})}, **who)
        db.audit("case.status", {"from": case["status"], "to": "resolved", "reason": reason}, **who)
        told = f" Confirmed answer: {request['text']}" if request["text"] else ""
        note = comment.strip() and comment.strip().rstrip(".") + "."
        db.add_message(case_id, "event", f"{user['name']} confirmed in msg #{msg['id']} that the problem is solved.{told}" if msg else
                       " ".join(x for x in (f"{user['name']} confirmed the problem is solved.", note) if x) + told,
                       author_id="agent" if by_agent else user["id"])
        publish(case, text)
    return text


def publish(case: dict, resolution: str) -> None:
    """A resolved case becomes knowledge for later ones. Belongs into the transaction that resolves it."""
    knowledge.add_item(f"CASE-{case['id']}", "case_resolution", f"Case #{case['id']}: {case['title']}",
                       f"Category: {(case['classification'] or {}).get('category', 'unknown')}\nProblem: {case['summary'] or case['description']}\n"
                       f"Resolution: {resolution}", f"case:{case['id']}")
