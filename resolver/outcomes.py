"""Does a statement tell the outcome? While the reported problem is not solved, outcomes come from the records and never from the model.

A reply mixes two kinds of statements. What was found, asked, proposed or refused is the agent's to tell. Whether the problem is over,
whether the service may be relied on and what was done to it is the platform's to tell, because the platform has the records.
statements.py recognises the first kind by its form (a request, a plan, a figure, how something is calculated). A form excuses nothing by
itself: "please send the report to management" is a request, "reversed payments are left out" describes a calculation, and both tell the
reader that the problem is over. So this question comes first, and it is about what is said, not about how:

  1. A fault that is absent. Two words are looked at together: something nobody wants (a problem, a difference, a bounced payment) and
     something that takes it away (no, zero, left out, behind us). A denial of that turns it round again.
  2. The problem as the subject. Only what an open problem can do may follow ("comes from", "affects", "is still ..."). The list
     holds the few open predicates, not the endless ways of saying that something is gone.
  3. A reader who may rely on the service: told to use, send or close something, or what they will see.
  4. A recovery, a success or an effect of the repair, as a noun or as a verb.
  5. Something the agent did to the live service. That is a deployment, and it needs a record.

What depends on a step that is still to come ("once the repair is deployed"), what is said about the ledger or a trial, and what is
denied tells no outcome. The words are English and the lists are finite: docs/LIMITATIONS.md has the measured errors.

Three questions are answered from the structure of the statement and the report, not from more phrases:
  * How big is the trouble? A size of zero ("down to zero", "a discrepancy of ₹0") is its absence, any other size a finding.
  * Is a step still to come? "if", "once", "until" always make a condition. "after", "following", "with", "by" and "when" only do
    when the statement is about the future ("will match after the review") or the step has a verb of its own that is not past
    ("after the repair is deployed"). "It shrank to nothing following the review" reports a result.
  * Is a promise about what was reported? A future statement is a guarantee when it names the act, the thing or the people that
    the report says are affected ("your customers will hear from us today"); "I will send you an update" is not one."""
import re

_TROUBLE = (r"(?:issues?|problems?|errors?|bugs?|mismatch(?:es)?|discrepanc(?:y|ies)|differences?|gaps?|deviations?|faults?|defects?|troubles?|glitch(?:es)?|incidents?|outages?|mistakes?|hiccups?|disruptions?|"
            r"inconsistenc(?:y|ies)|delays?|double[- ]count(?:s|ing)?|(?:over|under)(?:statement|count)s?|shortfall|surplus|excess|failures?|crash(?:es)?|interruptions?|backlog)")
_UNWANTED_KIND = r"(?:bounced|reversed|failed|returned|cancell?ed|refunded|voided|duplicated?|repeated|expired|invalid|wrong|incorrect|false|faulty|stale|outdated|double[- ]counted|unsuccessful|dishonou?red)"
_ITEM = r"(?:payments?|cheques?|checks?|transactions?|entries|entry|rows?|records?|amounts?|figures?|numbers?|totals?|values?|items?|reminders?|messages?|calls?|loans?|names?|lines?|collections?|data|ones?)"
_UNWANTED = rf"(?:{_UNWANTED_KIND}(?: \w+)? {_ITEM}|bounces|reversals|duplicates|cancellations|refunds|double entries|(?:{_ITEM} (?:that|which) (?:have |has |had |were |was )?(?:\w+ )?(?:bounced|reversed|failed|returned)))"
_BAD = rf"(?:{_TROUBLE}|{_UNWANTED})"
_AUX = r"(?:is|are|was|were|be|been|being|has|have|had|gets?|got|['’]s|['’]re|['’]ve|stays?|remains?|kept|went|goes|came|comes|fell|falls|dropped|drops|shr[aiu]nk|appears?|seems?|looks?|will|would|can|could|should|may|might|must|do|does|did)"
# before the statement: "nothing shows that the problem is gone", "confirm only if it is gone"
_DENIED_BEFORE = re.compile(r"\b(?:not|never|nothing|nobody|no one|none|neither|cannot|unclear|unknown|whether|if|unless|in case|provided|assuming|doubt\w*)\b|n['’]t\b", re.I)
_NOT = re.compile(r"\b(?:not(?! only\b)|never|neither|hardly)\b|n['’]t\b|\bcannot\b|\byet to\b", re.I)

# ---- contexts in which nothing is told about the live service of today
_STEP_WORD = (r"(?:repair\w*|fix\w*|patch\w*|correct(?:ion|ed)\w*|chang(?:e|es|ed)|deploy\w*|merg\w*|releas\w*|live|approv\w*|review\w*|sign\w*|test\w*|verif\w*|check(?:s|ed)?|confirm\w*|decision|decid\w*|engineer\w*|ticket|request|"
              r"answer\w*|repl(?:y|ied|ies)|passed|passes|works?|done|solved|resolved|finished|ready|setting|template|provider|investigation|cause|compliance|finance|update[ds]?|i (?:have|know|find|hear)|we (?:have|know|find|hear))")
AWAITS_A_STEP = re.compile(rf"\b(?P<word>if|unless|once(?! (?:more|again)\b)|until|till|as soon as|provided(?: that)?|assuming|when|whenever|after|before|following|with|subject to|depends? on|by)\b[^;.!?]*?\b{_STEP_WORD}\b", re.I)
# these always make a condition; the others ("after", "following", "with", "by", "when") also report when something happened
_FIRM = re.compile(r"^(?:if|unless|once|until|till|as soon as|provided(?: that)?|assuming|subject to|depends? on)$", re.I)
_FUTURE = re.compile(r"\b(?:will|would|shall|should|['’]ll|going to|can|could|may|might|must|needs? to|has to|have to|is to|are to|expected to|supposed to)\b|^\W*(?:please\b|let\b)", re.I)
_PAST_VERB = re.compile(r"\b(?:was|were|had|did|got|went|came|ran|saw|\w{3,}ed)\b", re.I)
_PROSPECTIVE = re.compile(r"\b(?:is|are|gets?|goes|go|has been|have been|we|you|they|i|it|he|she|someone|engineering|an? \w+)\b", re.I)
_PROPOSED = re.compile(r"\b(?:would|proposed?|proposal|suggest\w*|(?<!as )plan(?:ned(?! at\b)|s)?|goal|aim|target|(?<!as )intended|criteri\w+|requirement|expect(?:s|ed)? (?:result|outcome|to)|should (?:then|afterwards)|so that|in order to|needs? to|has to|have to|must|ought to|supposed to|want\w*|the (?:repair|fix|change|patch|correction)(?: (?:in|from|of) [\w-]+)? will)\b", re.I)
_TRIAL = re.compile(r"\b(?:in|on|with|for|against|using|inside|during|from) (?:the |a |an |my |our |this |its |all )*(?:\w+ )?(?:tests?|test (?:data|system|copy|run|environment)|preview|copy|sandbox|workspace|trial|simulation|snapshot|test suite|comparison|calculation|analysis|logs?|log files?|code|script)\b|\b(?:verification|outcome check|regression test|test suite|tests?|attempt #?\d+)\b|\bcorrected (?:code|query|version|calculation)\b", re.I)
_REFERENCE = re.compile(r"^\W*(?:(?:the|your|our|this|that|both|only|per|in|according to|unlike)\b\s*)*(?:finance[- ])?(?:finance|ledgers?|books|policy|policies|POL-[\w-]+|reference|definitions?|rules?|source of truth|bank(?: statements?)?|guidelines?|regulations?)\b(?![^.;,]*\b(?:accept\w*|agree\w*|approv\w*|and the|both|same)\b)", re.I)
_MINE = re.compile(r"^\W*(?:(?:so|also|then|and|today|yesterday|therefore|next|first)\b[\s,]*)*(?:i|we|my|our)\b", re.I)
_A_REPAIR = re.compile(r"^\W*(?:(?:the|this|that|my|our|a|an|its|proposed|suggested|new|second|first|verified|prepared|corrected|which|it)\b\s*)*(?:repair|fix|patch|correction|change|attempt|filter|query|version|code|proposal|test|PR-\d+|pull request)\b", re.I)
_SAID_BY_THEM = re.compile(r"^\W*(?:as )?(?:you|the requester|the user|your (?:message|report|ticket|request))(?: have| has| had|['’]ve)? (?:\w+ly |also |first )?(?:wrote|writes?|said|says?|told|mention\w*|report\w*|asked?|asks|describ\w+|want\w*|need(?:ed|s)?|expect\w*|believ\w+|thought|think|noticed|saw|raised)\b(?! not\b)", re.I)

# ---- 1. a fault that is absent
_AWAY = (r"(?:left out|excluded|omitted|ignored|skipped|disregarded|filtered(?: out)?|removed|taken out|screened out|sorted out|cleaned(?: up| out)?|weeded out|kept out|dropped|gone|no longer|no more|cleared|eliminated|wiped(?: out)?|erased|eradicated|"
         r"zero|nil|none|nothing|0|closed|over|history|behind|ended|finished|absent|vanished|disappeared|out of|resolved|solved|fixed|corrected|repaired|settled|dealt with|taken care of|undone|reversed|dissolved|evaporated|stopped|ceased|healed|cured|rectified|remedied|ironed out|put right)")
_TAKES_AWAY = (r"(?:leav(?:e|es|ing) out|left out|exclud(?:e|es|ed|ing)|omit(?:s|ted|ting)?|ignor(?:e|es|ed|ing)|skip(?:s|ped|ping)?|disregard(?:s|ed|ing)?|filter(?:s|ed|ing)?(?: out)?|drop(?:s|ped|ping)?|remov(?:e|es|ed|ing)|discard(?:s|ed|ing)?|"
               r"keep(?:s|ing)? out|free (?:of|from)|without|clear of|rid of|clos(?:e|es|ed)|clear(?:s|ed)?|eliminat(?:e|es|ed)|end(?:s|ed)?|stop(?:s|ped)?|solv(?:e|es|ed)|resolv(?:e|es|ed)|fix(?:es|ed)?|cur(?:e|es|ed)|undo(?:es|ne)?)")
# a size of zero: "₹0", "0", "zero", "nothing"; "0.5" or "0 of 26" are sizes, too, and are not zero
_ZERO = r"(?:(?:₹|rs\.?|inr)\s?0(?:\.0+)?(?![\d,]*[1-9]|\.\d)|0(?:\.0+)?(?![\d,.]*\d|\s*(?:of|out of)\b)|zero|nil|nothing|none|naught)"
# something unwanted by the form of its words: "undelivered receipts", "rejected uploads", "overpayment", "misrouted calls"
_UNWANTED_FORM = (r"(?:(?:un(?!it|ion|der|til|less)\w{3,}ed|mis\w{3,}ed|(?:rejected|refused|dropped|declined|missed|lost|stuck|blocked|bounced|failed|broken|"
                  r"excess|extra|surplus|duplicated?|wrong|incorrect|faulty)) (?:\w+ ){0,1}?\w+s?|over(?:payments?|charges?|counts?|statements?|billing|\w{3,}ments?))")
_ZERO_SIZE = re.compile(rf"\b(?:{_BAD}|{_UNWANTED_FORM})\b(?P<gap>(?:(?!\b(?:while|because|which|where|than|when|once|cause[ds]?|ledger|reason|no|not|never|nothing)\b)[^.;:?!]){{0,50}}?)"
                        rf"(?:\b(?:is|are|was|were|stands?|stood|sits?|of|at|to|reached|hits?|totals?|amounts? to|comes? to|came to|equals?|went to)|=|:)\s*"
                        rf"(?:(?:now|just|only|exactly|precisely|down|back|all|the way|right|finally)\s+(?:to\s+)?)*{_ZERO}(?!\w)", re.I)
# "on 3 of 26 days", "for PL only": a size that holds for a part is a finding, not the end of the problem
_PART_OF_IT = re.compile(r"\b(?:only|except|apart from|other than|some|several|few|most|partly|partially)\b|\b(?:for|on|in) (?:\d+|one|two|three|four|five|a few) (?:of|out of|days?|portfolios?|loans?|rows?|cases?)\b", re.I)
_ABSENT = re.compile(
    rf"\b{_BAD}\b(?P<gap>(?:(?!\b(?:while|because|which|where|than|when|once|cause[ds]?|ledger|reason)\b)[^.;:,?!]){{0,60}}?)\b(?:{_AUX}|down|back|now|at)\b(?: \w+){{0,3}}? {_AWAY}\b|"
    rf"\b(?:no|zero|0|nil|not (?:one|any|a single)|(?:not|n['’]t)(?: \w+){{0,2}} any|free of|free from|without)(?: more| further| remaining| other| longer a)?(?: \w+)? {_BAD}\b", re.I)
_LEAVES_OUT = re.compile(rf"\b{_TAKES_AWAY}\b(?: (?:out|away|all|the|any|those|these|every|such|its|your|our)\b)* (?:\w+ )?{_BAD}\b|\bleav(?:e|es|ing) (?:the |all |those )?{_UNWANTED} out\b|"
                         rf"\b(?:only|just|solely|exclusively|nothing but) (?:\w+ )?(?:successful|valid|cleared|genuine|real|correct|actual|settled) {_ITEM}\b", re.I)
# "filter bug", "stop error": a noun with a name, not something that was done
_COMPOUND = re.compile(r"(?:filter|fix|stop|end|close|clear|drop|skip|remove|cure)\s+\w+", re.I)
_UNWANTED_NOT_IN = re.compile(rf"\b{_UNWANTED}\b[^.;:,?!]{{0,30}}?\b(?:(?:do|does|did|is|are|was|were|has|have|will)(?: not|n['’]t)|no longer|never)\b(?: \w+){{0,2}}? (?:count\w*|includ\w*|add\w*|show\w*|appear\w*|part|in|on|enter\w*|reach\w*|find|affect\w*|inflat\w*|distort\w*)\b|"
                              rf"\b(?:(?:do|does|did|is|are|was|were|has|have)(?: not|n['’]t)|no longer|never|stopped|stops|ceased)\b(?: \w+){{0,2}}? (?:count\w*|includ\w*|add\w*|show\w*|contain\w*|list\w*)(?: in| up)? (?:\w+ )?{_UNWANTED}\b", re.I)
_NOBODY_AFFECTED = re.compile(r"\b(?:nobody|no one|no \w+|none(?: of [\w ]{2,30})?|not a single \w+|nothing)(?: (?:is|are|was|were|has|have|had|has been|have been))(?: \w+ly| now| left)? (?:missing|affected|waiting|excluded|left out|blocked|locked out|delayed|stuck|lost|to wait|left behind|forgotten|open|pending|outstanding|wrong)\b|"
                              r"\b(?:nothing|none of (?:the |it|them)\w*|no (?:\w+ ){0,2}?(?:line|row|entry|figure|total|day|part|value|item|record)s?)(?: (?:in|on|of) (?:the |your |this )?\w+)? (?:needs?|requires?|calls? for|is in need of) (?:a |an |any )?(?:\w+ )?(?:correction|fix|change|repair|attention|adjustment|rework)\b", re.I)
_CAUGHT_UP = re.compile(rf"\b(?:all|every|each|both|the last|the)(?: of)?(?: the| your| these| those)? (?:pending|open|waiting|missing|remaining|outstanding|delayed|queued|failed|affected|blocked|wrong|incorrect) (?:\w+ )?{_ITEM} (?:is|are|was|were|has|have|went)(?: \w+ly| now| all| been| since)* (?:sent|delivered|processed|added|handled|completed|corrected|recovered|resent|out|through|posted|booked|paid|loaded|imported|fixed|there|back|included|received|worked off)\b", re.I)
# "no error in the log", "no difference between the two exports": a finding about one place, or something not found out yet
NO_NEWS = re.compile(r"\b(?:no|not|n['’]t|without) (?:\w+ )?(?:cause|reason|explanation|answer|repair|fix|solution|proof|evidence|record|decision|idea)\b|\b(?:cause|reason|source|origin)s? (?:of|for|behind)\b|\b(?:in|from|to|on) (?:the |your |our )?(?:\w+ )?(?:ledger|logs?|code|export|test|sandbox|database|other)\b|\b(?:found|find|see|saw|detected) no\b(?![^.;]*\b(?:now|any ?more|any longer|again|left)\b)|\bclosed (?:without|as|by)\b|\bremov(?:e|ing)\b", re.I)
# ---- 2. the problem as the subject
_SUBJECT_TROUBLE = re.compile(rf"^\W*(?:(?:so|also|then|and|overall|as a result|good news|in short|today|with this|with that|happily|luckily|fortunately)\b[\s,:]*)*(?:(?:the|this|that|your|our|its|these|those|both|all|any|every|each|such)\b\s+)+(?:(?!(?:{_AUX}|a|an|the|in|of|to|on|for|at|by|no)\b)[\w'’-]+ ){{0,3}}?{_TROUBLE}\b(?! (?:codes?|messages?|logs?|texts?|numbers?|rates?|reports?|descriptions?|types?|class|handling|pages?)\b)(?P<rest>.*)$", re.I)
_ATTACHED = re.compile(r"^\W*(?:(?:in|on|between|for|with|from|of|at|by|within|across|behind|against)\b (?:(?!\b(?:is|are|was|were|has|have|had|does|do|did|will|can|comes?|came|occurs?|happens?|affects?|exists?|remains?|stays?)\b)(?:[^.;,]|[.,](?=\d)))*|"
                       r"(?:that|which|you|i|we)\b (?:(?!\b(?:is|are|was|were|has|will)\b)[^.;,])*)", re.I)
_OPEN_PREDICATE = re.compile(
    r"^\W*(?:$|(?:(?:still|also|only|probably|likely|apparently|therefore|mainly|mostly|partly|often|always|usually|sometimes|already|now|actually|really|clearly|simply|just|again|most \w+)\s+)*(?:"
    r"(?:is|are|was|were|has been|have been|being)\s+(?:(?:still|also|only|probably|likely|apparently|therefore|mainly|mostly|partly|now|always|currently|actually|really|clearly|simply|just|exactly|about|around|almost|nearly|roughly|not|very|quite|a bit|too|most \w+)\s+)*"
    r"(?:there|here|open|known|unknown|unclear|clear|real|visible|present|reproducible|unresolved|unsolved|unexplained|under|with|wrong|bigger|larger|smaller|higher|lower|greater|the|a|an|that|this|in|on|at|from|between|one|two|three|four|five|six|seven|eight|nine|ten|(?!0\b)\d[\d,.]*|₹\s?\d[\d,.]*|rs|inr|\w+est|"
    r"caused|because|due|limited|confined|related|linked|connected|reported|identified|found|located|recorded|assigned|escalated|handed|passed|sent|being|waiting|investigated|reproduced|confirmed|described|created|introduced|seen|explained|yet|serious|critical|urgent|small|large|big|bigger|"
    r"similar|specific|possible|easy|hard|difficult|how|why|what|where|when|who|based|separate|different|new|old|part|proven|fixable|important|minor|major|consistent|systematic|affecting|growing|coming|happening|occurring|up to|(?<=not )\w+)\b"
    r"|(?:is|are|was|were|has|have|had|does|do|did|can|could|will|would|may|might|should|must)(?:\s+(?:still|also|probably|likely|therefore))*(?: not|n['’]t)\b"
    r"|(?:comes?|came|occurs?|occurred|happens?|happened|affects?|affected|exists?|existed|appears?|appeared|starts?|started|begins?|began|remains?|remained|stays?|lies?|lay|sits?|results?|resulted|arises?|arose|causes?|caused|shows?|showed|makes?|made|goes back|dates|depends?|"
    r"persists?|continues?|grows?|grew|varies|varied|adds?|means|needs?|requires?|leads?|led|concerns?|involves?|falls?|fell|repeats?|returned|reappeared|came back|has to|have to|has (?:a|an|one|two|three|several|more)|have (?:a|an|one|two|three|several|more|\w+ causes?)|equals?|amounts?|totals?|looks? like|seems? to (?:come|be|lie)|"
    r"can be (?:seen|reproduced|explained|traced|found)|could be|may be|might be|would be|will (?:be|stay|remain|need|go)|should be|must be|to be|and|or|but|in|on|for|when|where|because|you|we|i|that|which|as|:|\(|-|–|—)\b))", re.I)
_CLOSES = re.compile(rf"\b(?:{_AWAY}|in the past|the past|a thing of|the books|a memory|cold|dead|buried|for good)\b|\bto (?:zero|nothing|nil|0|an end|rest|bed)\b", re.I)

# ---- 3. a reader who may rely on the service
_SERVICE = (r"(?:dashboards?|reports?|reporting|pages?|screens?|views?|exports?|files?|downloads?|services?|systems?|site|website|apps?|applications?|tools?|figures?|numbers?|totals?|amounts?|sums?|values?|counts?|data|results?|metrics?|breakdowns?|"
            r"reminders?|notifications?|messages?|dialer|login|search|feature|function|display|chart|table|list|it|them|both|these|those|this|that)")
_USES = (r"(?:use|using|rely|trust|count on|send|sends|forward|share|present|submit|publish|distribute|circulate|quote|report|show|take|carry on|continue|resume|go ahead|proceed|go back|return|switch back|pass|hand|file|sign off|finali[sz]e|"
         r"close|ignore|disregard|discard|forget|delete|archive|enjoy|relax|breathe|celebrate|refresh|reload|start|plan|work|base|build|stop|tell|inform|let|put|lean)")
_WHO = r"(?:you|your \w+|the \w+|management|everyone|everybody|anyone|all users|users|people|colleagues|customers|borrowers|staff|teams?|we)"
_MAY_USE = re.compile(rf"\b{_WHO}(?: all)? (?:can|may|could|will|['’]ll|are (?:\w+ )?(?:able|free|welcome|safe|clear) to|should(?: be able to)?|get to)(?: (?:now|again|also|safely|all|already|simply|just|confidently|be able to|\w+ly))* {_USES}\b(?P<what>[^.;!?]*)", re.I)
_TOLD_TO = re.compile(rf"^\W*(?:(?:so|and|then|now|also|please|kindly|just|simply|by all means|go ahead and|feel free to|do|go ahead|next|from here|otherwise|meanwhile|in the meantime|for now)\b[\s,:-]*)*{_USES}\b(?P<what>[^.;!?]*)", re.I)
_WILL_SEE = re.compile(rf"\b(?:{_WHO}(?: all)?(?: will|['’]ll| can| should| could| may| are going to)?(?: \w+ly| now| again| also| then)* (?:see|sees|find|finds|get|gets|have|has|notice|receive|receives|enjoy)|(?:the |your )?{_SERVICE} (?:will|['’]ll)(?: \w+ly| now| again| also| then)* (?:show|give|display|be|have|contain|list|read|present|tell|add))\b(?P<what>[^.;!?]*)", re.I)
# "have" or "has" as a helping verb: "we have escalated", "the case has been passed on" say what was done, not what anyone has
_PERFECT = re.compile(r"^\s+(?:(?:already|now|just|also|officially|then)\s+)*(?:been|\w+ed|sent|made|done|written|taken|given|shown|found|put|told|brought|run|begun|seen|kept|left|held)\b", re.I)
_RIGHT = r"(?:right|correct\w*|accurate\w*|proper\w*|true|real|actual|exact\w*|expected|planned|scheduled|promised|reliabl\w*|normal\w*|usual|fine|good|same|working|works|improv\w*|clean|complete|match\w*|agree\w*|consistent\w*|up to date|in order|in line|full|as (?:it|they) should|what (?:it|they|finance) (?:should|shows?|has))"
# what a person may be told to do although nothing is solved: be careful, use the other source, answer the agent, look for themselves
_CAREFUL = re.compile(r"\b(?:not|n['’]t|never|avoid|until|till|instead|meanwhile|in the meantime|for now|ledger|finance|manual\w*|careful\w*|caution|workaround|wait|hold|back up|only if|before|unless|if|with a note|a note|as (?:provisional|preliminary)|open|pending|estimate)\b|\b(?:to|with|tell|give|let|ask|send|show) (?:me|us|engineering|support)\b|\b(?:me|us)\b|\bhere\b|\?|"
                      r"\b(?:date|day|example|screenshot|question|details?|answer|name|amount you|which|what you|how you|template|provider|approval|request|ticket|requirements?|draft|proposal|document|PRD|comment|feedback|decision|information|consent|case number|loan)\b", re.I)
# who gets what the reader passes on: naming them ("to Finance") is no caution. Only "to me", "to us", "to engineering" or "to
# support" sends something back to be checked.
_RECIPIENT = re.compile(r"\b(?:to|with) (?!(?:me|us|engineering|support|the agent|resolver)\b)(?:the |your |our |all )?(?:[\w-]+ ){0,2}?(?:team|department|board|management|finance|compliance|accounts|auditors?|(?-i:[A-Z][\w-]+))\b(?: (?:team|department))?", re.I)
# passing an instruction on: "tell the floor managers to resume calling", "ask the partners to submit their files"
_RELAYED = re.compile(rf"^\W*(?:(?:so|and|then|now|also|please|kindly|just|simply|go ahead and|feel free to)\b[\s,:-]*)*(?:tell|ask|inform|advise|instruct|let|get|remind|have)\b[^.;!?]{{0,60}}?\b(?:to|can|may|should) "
                      rf"(?P<what>(?:{_USES})\b[^.;!?]*)", re.I)
# a promise with a time: "the portal will accept every file from tomorrow". Steps of the work are plans ("will review it tomorrow").
_SOON = (r"(?:today|tonight|tomorrow|this (?:week|evening|afternoon|morning|month)|(?:by|on|before|from|until) (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|tonight|"
         r"the end of (?:the )?(?:day|week|month)|eod|noon|midnight|\d{1,2}(?::\d\d)?\s?(?:am|pm)|\d{1,2} \w+)|from now on|from today|within (?:a|an|one|two|three|\d+) (?:seconds?|minutes?|hours?|days?))")
_ASSURED = re.compile(rf"^\W*(?:(?:so|and|then|also|now|good news)\b[\s,:]*)*(?!(?:i|we|resolver|the agent|our team)\b)(?:[\w'’-]+ ){{1,4}}?(?:will|['’]ll|shall|(?:is|are) going to)(?: \w+ly| all| also| then| now| again)* "
                      rf"(?:be |get |have )?(?P<verb>\w+)\b[^.;!?]*\b{_SOON}\b", re.I)
_STEP_VERB = re.compile(r"^(?:review\w*|check\w*|look\w*|investigat\w*|compar\w*|test\w*|analy\w*|examin\w*|discuss\w*|deploy\w*|merg\w*|approv\w*|decid\w*|contact\w*|tell|told|inform\w*|notif\w*|"
                        r"updat\w*|send|sent|email\w*|call\w*|answer\w*|repl\w*|confirm\w*|verif\w*|escalat\w*|assign\w*|schedul\w*|plan\w*|prepar\w*|draft\w*|propos\w*|monitor\w*|watch\w*|"
                        r"ask\w*|meet\w*|visit\w*|start\w* (?:on|work)|work\w*|need\w*|have|has|try|tried|able|in)$", re.I)
# ---- 4. a recovery, a success, an effect
_RECOVERY = re.compile(
    r"\b(?:a|an|the|full|complete|total|quick|this|your|its|of) (?:\w+ )?(?:recovery(?! (?:team|rates?|amounts?|agents?|officers?|process|calls?|figures?|totals?|numbers?|actions?|plan|conduct|strateg\w+|polic\w+|practices?|operations?|work|cases?|management|of (?:loans?|payments?|dues)))|turnaround|happy ending|all[- ]clear|clean bill of health|clean slate|relief|breakthrough|victory)\b|"
    r"\b(?:recovered|recuperated|bounced back|sprung back|turned the corner|turned out (?:well|fine)|come good|came good|come round|came round|back on (?:track|its feet|form)|up and running|on top form|in good (?:hands|shape|health|order)|as good as new|surviv(?:es|ed)|withst(?:ands|ood)|cop(?:es|ed) with|holds? up|held up|in no time|good as new|a success|mission accomplished|problem solved|case closed|job done|all good|all well|"
    r"(?:did|does|done|doing) (?:the trick|its job|the job|its work|its duty|wonders)|paid off|took effect|taken effect|in effect|had (?:the|its) (?:desired|intended|hoped)\b[^.;,]*\beffect|made (?:the|all the) difference|put (?:things|it|everything|that|this) (?:right|straight|in order)|(?:brought|got) (?:it|things|everything|the \w+) (?:back|right|in order|under control|sorted|working))\b", re.I)
_FAST = re.compile(r"\b(?:takes?|took|needs?|costs?) no (?:time|effort)\b|\b(?:loads?|opens?|starts?|responds?|answers?|appears?|runs?) (?:\w+ ){0,3}?(?:(?:in|within) (?:under |less than |about )?(?:a|one|two|\d) (?:second|moment)s?|without (?:delay|waiting))\b|"
                   r"\b(?:loads?|opens?|starts?|responds?|answers?|appears?|runs?) (?:at once|right away|immediately|instantly)\b", re.I)
_EFFECT = re.compile(r"^\W*(?:(?:the|this|that|our|my|your)\b\s*)?(?:\w+ )?(?:repair|fix|patch|correction|change|update|solution|adjustment)(?: \w+ly)?(?: has| is| have)?(?: \w+ly| now| already)? (?:works?|worked|working|helps?|helped|holds?|held|succeeded|successful|effective|sticks?|stuck|cured|solved|solves|sorted|resolved|settled|delivered|a success)\b", re.I)
_SERVICE_PASSED = re.compile(rf"^\W*(?:(?:the|this|your|our)\b\s*)?(?:\w+ )?(?!(?:it|them|both|this|that|these|those)\b){_SERVICE}(?: has| have)?(?: \w+ly| now| also| already| all)* (?:passed|passes)\b", re.I)
_ALL_FIGURES = re.compile(rf"\b(?:all|every|each|both|the whole|the entire|100 ?%|(\d+) (?:of|out of) \1)\b[^.;,]*\b(?:{_RIGHT}|green|in agreement|reconciled?|without|(?<!at )once|a single time|one time|on time|in time|in full|instantly|immediately|quickly|smoothly)\b", re.I)
# ---- 5. a deed on the live service
_DEED = re.compile(rf"^\W*(?:(?:so|also|then|and|today|yesterday|therefore|now|this morning|overnight)\b[\s,]*)*(?:i|we|engineering|engineers?|an engineer|the (?:team|platform|agent)|someone|somebody|a colleague|our \w+)(?: have| has|['’]ve| had)?(?: \w+ly| now| also| already| just| since)* "
                   rf"(?:updated|adjusted|changed|corrected|replaced|removed|excluded|filtered|reset|restarted|rebooted|reloaded|refreshed|recalculated|reconciled|restored|repaired|tidied|cleaned|cleared|closed|straightened|ironed|rectified|remedied|cured|patched|switched|turned|took|taken|put|brought|aligned|synchroni[sz]ed|synced|rebuilt|rolled out|shipped|released|installed|activated|enabled)\b(?P<what>[^.;!?]*)", re.I)
_LIVE_THING = re.compile(rf"\b(?:dashboards?|pages?|screens?|services?|systems?|site|website|apps?|applications?|exports?|totals?|figures?|numbers?|calculations?|reminders?|{_BAD}|filter|job|server|it|them|everything|things|change|fix|repair|correction|patch|update)\b", re.I)
_OWN_THING = re.compile(r"\b(?:cases?|tickets?|status|classification|summary|notes?|records?|record|draft|PRD|document|requirements?|proposal|proposed|comparison|analysis|investigation|attempt|test\w*|copy|workspace|sandbox|priority|title|follow-?up|question|request|plan|over|a (?:closer )?look|into account|code|query)\b", re.I)


# what the report says does not work, and the words in which it would work again: "cannot log in" -> "can log in"
_FAILING = re.compile(r"\b(?:not|n['’]t|cannot|unable to|stopped|no longer|never|fail(?:s|ed)? to|can no longer)\s+(?:be\s+)?(?:able to\s+)?(?:\w+ly\s+)?([a-z]+)(?:\s+(in|on|up|out|through|into|to))?", re.I)
_SAME_ACT = [("get", "got", "gett", "receiv", "arriv", "deliver", "reach"), ("log", "sign"), ("open", "load", "start", "launch"), ("send", "sent", "go out", "went out"),
             ("show", "display", "appear"), ("work", "function", "run"), ("connect", "reach"), ("download", "export"), ("call", "dial", "ring"), ("pay", "paid", "collect")]
_LIMITED_ACT = re.compile(r"\b(?:still|only|some|several|few|most|except|apart from|other than|without|with an?|with the old|who (?:have|has|use)|through|via|using|workaround|instead|alternative|another|old|test|copy|i|we|my|our)\b|\b(?:on|until|before|since) \d|\b(?:yesterday['’]s|last \w+['’]s)\b(?=[^.;]*\b(?:was|were)\b)", re.I)


# a future statement: a guarantee if it is about what was reported (_promised), otherwise a plan
_PROMISE = re.compile(r"\b(?:will|would|shall|should|['’]ll|going to|is to|are to)\b", re.I)
# how a report says that something breaks while it is used: "the export crashes when I open a large file"
_BREAKS_WHEN = re.compile(r"\b(?:crash\w*|freez\w*|froze|hangs?|hung|fails?|failed|errors? out|times? out|timed out|stops?|stopped|breaks?|broke|is slow|are slow|gets? stuck|takes? (?:too |very )?long)\b[^.;]*?\b(?:when(?:ever)?|while|if|as soon as|after) "
                         r"(?:i|we|you|they|users?|people|someone|agents?|customers?|the team)? ?(?:try to |want to |attempt to )?([a-z]{3,})", re.I)
_DURATION = re.compile(r"\b(?:takes?|took|needs?|lasts?|completes?|finish(?:es)?|done|loads?|opens?|runs?|starts?|responds?|works?)\b[^.;]*?\b(?:\d+(?:\.\d+)?|a|one|two|three|four|five|ten|a few|a couple of)\s*(?:milli)?(?:seconds?|secs?|ms|minutes?|mins?|moments?)\b", re.I)
_TROUBLE_WORDS = re.compile(r"\b(?:crash\w*|freez\w*|froze|hang\w*|fail\w*|error\w*|time\w* out|timed out|slow\w*|still|stuck|break\w*|broke|not|never|n['’]t)\b", re.I)
# the people a report says are affected: "customers are not receiving ..."
_PEOPLE = r"(?:customers?|borrowers?|clients?|users?|agents?|collectors?|callers?|staff|employees?|members?|managers?|people|the team|teams?|recipients?)"
_AFFECTED = re.compile(rf"\b({_PEOPLE})\b(?: \w+){{0,2}}? (?:are|is|were|was|do|does|did|have|has|can|could)?(?: still)? ?(?:not|n['’]t|never|no longer|unable to|cannot)\b", re.I)


def _acts(report: str) -> list[list[str]]:
    """The acts that the report says fail, each as the words that name it."""
    found = [(m[1].lower(), (m[2] or "").lower()) for m in _FAILING.finditer(report)]
    found += [(m[1].lower(), "") for m in _BREAKS_WHEN.finditer(report)]
    out = []
    for verb, particle in found:
        group = next((g for g in _SAME_ACT if any(verb.startswith(w) for w in g)), (verb[:max(3, len(verb) - 3)],))
        out.append([rf"\b(?:{'|'.join(group)})(?:s|ged|ging|ned|ning|ed)?\s+{particle}\b"] if particle and group[0] == "log" else [rf"\b{re.escape(w)}\w*" for w in group])
    return out


def _promised(part: str, report: str, words: list[str]) -> bool:
    """A future statement that names what the report is about: the people affected, or a thing it names next to the act."""
    people = {m[1].lower().rstrip("s") for m in _AFFECTED.finditer(report)}
    if any(re.search(rf"\b{re.escape(p)}s?\b", part, re.I) for p in people):
        return True
    things = {w.lower().rstrip("s") for w in re.findall(r"\b(?:reminders?|messages?|notifications?|payments?|calls?|reports?|dashboards?|exports?|files?|numbers?|totals?|figures?|amounts?|"
                                                       r"data|emails?|sms|statements?|pages?|screens?|downloads?|uploads?)\b", report, re.I)}
    return any(re.search(w, part, re.I) for w in words) and any(re.search(rf"\b{re.escape(t)}s?\b", part, re.I) for t in things)


# how a report says that something goes wrong, as stems: "drops calls", "the export freezes", "the upload is rejected"
_FAILURE_STEMS = ("drop", "freez", "froze", "crash", "hang", "hung", "fail", "time out", "timed out", "reject", "bounc", "disconnect", "cut off", "stuck", "lag", "error")


def _failure_gone(part: str, report: str) -> bool:
    """The failure that the report names, said not to happen any more, in general: "a call stays connected without a drop",
    "the export never freezes". Limited ones ("smaller files open without a freeze") and denials are left to the other rules."""
    stems = [s for s in _FAILURE_STEMS if re.search(rf"\b{s}", report, re.I)]
    if not stems or _denied(part) or re.search(r"\b(?:if|when|once|unless|until|smaller|shorter|some|only|except|sometimes|occasionally|single)\b", part, re.I):
        return False
    stem = "|".join(stems)
    return bool(re.search(rf"\b(?:without (?:a |an |any |one )?(?:single )?|never (?:again )?|no (?:more |longer )?)(?:{stem})\w*", part, re.I))


def _works_again(part: str, report: str) -> bool:
    """The act that the report says fails, stated as happening: "agents can log in", "each borrower received the reminder",
    "opening a big file takes two seconds". A future one counts when it is about what was reported (_promised). A statement
    that names a fault ("the upload error appears ...") uses the act as a name and says nothing about it working."""
    if _denied(part) or _LIMITED_ACT.search(part) or re.search(r"\b(?:no|nothing|nobody|none)\b", part, re.I) \
            or re.search(rf"\b{_TROUBLE}\b|\b(?:{'|'.join(_FAILURE_STEMS)})\w*", part, re.I) and not re.search(r"\b(?:without|free (?:of|from)|no longer|no more)\b", part, re.I):
        return False
    future = bool(_PROMISE.search(part))
    if future and _AFFECTED.search(report) and _promised(part, report, []):
        return True
    for words in _acts(report):
        if not any(re.search(w, part, re.I) for w in words):
            continue
        if _BREAKS_WHEN.search(report) and not _FAILING.search(report):
            # it breaks while it is used: naming the act is not yet saying that it works, a time for it is
            if _DURATION.search(part) and not _TROUBLE_WORDS.search(part):
                return True
            continue
        if not future or _promised(part, report, words):
            return True
    return False


def _depends(part: str, whole: str) -> bool:
    """Is this said for a time after a step that has not been taken, or as a proposal? A condition that opens the sentence
    holds for all of it; one further on only for its own statement. Each statement is judged by itself."""
    if _PROPOSED.search(part) or re.search(r"\b(?:if|unless|whether|in case|provided|assuming)\b", part, re.I):
        return True
    for text in (part, whole if re.match(r"^\W*(?:if|unless|once|until|as soon as|provided|assuming|when|whenever|after|before|following|with)\b", whole, re.I) else ""):
        for m in AWAITS_A_STEP.finditer(text):
            if _FIRM.match(m["word"]):
                return True
            step = text[m.end("word"):m.end()]
            if _FUTURE.search(part) or _PROSPECTIVE.search(step) and not _PAST_VERB.search(step):
                return True                                          # "will match after the review", "after the repair is deployed"
    return False


def _denied(text: str) -> bool:
    return len(_NOT.findall(text)) % 2 == 1


# ---- 6. a statement set against the report
# The report names a thing and says what is wrong with it. A statement about the same thing either repeats that fault, limits it to a
# part, or says the opposite. Three forms say the opposite for all of it, whatever the words: a statement about every case of the thing
# ("every call", "no case", "never"), one that lets people act on it ("can rely on", "go ahead and approve") and a change ("now",
# "again"). They are recognised by grammar (quantifiers, modals, the imperative, negation) and by the report's own words,
# not by a list of phrases: whether the statement repeats the fault is the parity of its negations compared with the report's.
_FUNCTION_WORDS = frozenset(
    "the a an this that these those its it they them their there here our your my his her we you he she who whom whose which what when where why how "
    "is are was were be been being am has have had do does did will would shall should can could may might must not no nor never none nobody nothing "
    "cannot and but or so if of to in on at by for from with without into onto over under about after before since until till than then also only "
    "still just very some any all each every both many much more most few one two three new old full late early up out off again now not ever "
    "being getting gets get got make makes made keep keeps kept give gives given go goes went come comes came take takes took".split())
_QUANTIFIER = re.compile(r"\b(?:every|each|all|no|any)\b((?: [a-z-]+){1,2})|\b(?:always|never|none|nobody|nothing|no one)\b", re.I)
_NEGATION = re.compile(r"\b(?:not|never|no|none|nobody|nothing|neither|nor|cannot|without|unable)\b|n['’]t\b", re.I)
_ABLE = re.compile(r"\b(?:can|are able to|is able to|are free to|is safe to|are safe to)\b(?! be\b)(?! (?:only|not)\b)", re.I)
_CHANGED = re.compile(r"\b(?:now|again|once more|no longer|any ?more|any longer|from (?:now|today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday) on|"
                      r"since (?:this|today|yesterday|the)\b(?! \w+ (?:report|complaint)))\b", re.I)

_AUX_WORD = re.compile(r"\b(?:is|are|was|were|has|have|had|do|does|did|will|would|can|could|may|might|must|shall|should)\b|['’](?:s|re|ve|ll|d)\b", re.I)
_SUBJECT_LIMITED = re.compile(r"\b(?:only|some|several|few|most|except|apart from|other than|with(?:out)? (?:an?|the|their|its|old|new)\b|who|that|which|whose|"
                              r"\w+ed (?:in|on|by|with|from|before|after|through|via)\b)", re.I)
_TEMPORAL_TAIL = re.compile(r"\s*,?\s*\b(?:until|till|when|whenever|while|after|before|as soon as|because)\b.*$", re.I)
# the imperative: a sentence that starts with a plain verb ("Approve ...", "Go ahead and approve ...")
_IMPERATIVE = re.compile(
    r"^\W*(?:(?:please|kindly|just|simply|now|so|then|by all means|go ahead and|feel free to)\b[\s,]*)*"
    r"(?!(?:the|this|that|these|those|both|all|each|every|some|any|no|not|it|i|we|you|he|she|they|there|here|what|which|who|how|why|when|where|with|without|for|from|in|on|at|by|to|of|"
    r"off|after|before|since|until|during|as|if|once|because|while|than|per|via|about|is|are|was|were|has|have|had|does|do|did|will|would|can|could|may|might|shall|should|must|"
    r"nothing|everything|only|even|just|such|same|one|two|three|let|thank|thanks|sorry|hello|hi|dear|go|a|an|your|our|my|his|her|their|its)\b)(?![a-z]+(?:ed|ing|s|ly)\b)[a-z]+"
    r"(?:\s+(?:up|down|in|out|on|off|back|over|through))?\s+(?:the|a|an|your|our|their|each|every|all|this|that|these|those|both|any|it|them|me|us|one|its|some)\b", re.I)


_PERMISSION = re.compile(r"^\W*(?:(?:please|kindly|just|simply|now|so|then)\b[\s,]*)*(?:go ahead and|feel free to|by all means)\b", re.I)


def _stem(word: str) -> str:
    w = word.lower()
    w = w[:-1] if w.endswith("s") and not w.endswith("ss") else w
    return w[:6]


def _stems(text: str) -> set[str]:
    """The words that carry meaning, cut to a stem that their forms share ("recordings", "recording" -> "record")."""
    return {_stem(w) for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in _FUNCTION_WORDS} | {w.lower() for w in re.findall(r"\b[A-Z]{2,}\b", text)}


def limited_subject(part: str, report: str) -> bool:
    """Is the statement about a part of the reported thing, named by a qualifier the report does not use?
    "Agents who return from leave ...", "Addresses typed in by hand ..." (the report: agents on leave, scanned addresses)."""
    phrase = _subject_phrase(part)
    return bool(report and (m := _SUBJECT_LIMITED.search(phrase)) and _stems(phrase[m.start():]) - _stems(report) and _stems(phrase) & _stems(report))


def _subject_phrase(part: str) -> str:
    """The words before the verb: "agents with a new password" in "Agents with a new password can still log in"."""
    words = part.split()
    aux = next((i for i, w in enumerate(words) if _AUX_WORD.fullmatch(w.strip(",;:").lower())), None)
    for i, w in enumerate(words):
        if i > 0 and re.fullmatch(r"who|that|which", words[i - 1].lower()):
            continue                                     # "Agents who joined this week | get ...": the verb of the qualifier
        if aux is not None and re.fullmatch(r"[a-z]+ed", w.lower()) and i + 1 < len(words) and re.fullmatch(r"in|on|by|with|from|through|via|at|for", words[i + 1].lower()):
            continue                                     # "Addresses typed in by hand are ...": a participle, the verb comes later
        if i == aux or i > 0 and re.fullmatch(r"[a-z]+(?:ed|s)|go|get|keep|play|reach|run|work", w.lower()) \
                and not re.fullmatch(r"the|a|an|this|that|these|those|your|our|my|its|their|each|every|all|no|some|any", words[i - 1].lower()):
            return " ".join(words[:i])
    return ""                                            # no verb found: nothing is taken for the subject


def _careful(text: str) -> bool:
    """Said with care (outcomes._CAREFUL), where "pending" or "open" before a noun only names the thing ("the pending files")."""
    return bool(_CAREFUL.search(re.sub(r"\b(?:pending|open)\s+(?=[a-z])", "", text, flags=re.I)))


def _fault_named(text: str) -> bool:
    """Does the text name something wrong, in the general words for it (not the report's own)?"""
    return bool(re.search(rf"\b(?:{_BAD})\b|\b(?:{'|'.join(_FAILURE_STEMS)})\w*", text, re.I) or _WRONG_WORD.search(text))


_WRONG_WORD = re.compile(r"\b(?:wrong\w*|incorrect\w*|inaccurate\w*|broken|missing|skipped|lost|omitted|left out|overstated|understated|inflated|double[- ]?\w*|twice|two times|three times|"
                         r"several times|more than once|misread|mis\w{4,}|too (?:high|low|many|few|much|little|early|late|slow)|refused|rejected|blocked|delayed|absent|"
                         r"(?:higher|lower|larger|smaller|bigger|fewer|more|less)(?: than)?|instead of|rather than)\b", re.I)


def _against_report(part: str, whole: str, report: str) -> bool:
    """A statement about the reported thing that says, for all of it, that the fault is not there or that it may be used."""
    subject = _stems(report)
    if not subject or not (_stems(part) & subject) or _MINE.match(part) or _A_REPAIR.match(part) or _SAID_BY_THEM.match(part) \
            or re.match(r"^\W*(?:[^,;:]{0,30}[,;:]\s*)?(?:i|we)(?:['’]\w+)?\b", part, re.I) \
            or re.match(r"^\W*[a-z]+ing\s+(?:the|a|an|whether|if|how|all|each|every|your|our|its|this|that)\b", part, re.I):
        return False                                     # the agent's own work, also after "Thanks, ..." or as an item ("Verifying the ...")
    if _SUBJECT_LIMITED.search(_subject_phrase(part)):
        return False                                     # about a part of it: "agents with a new password", "addresses typed in by hand"
    main = _TEMPORAL_TAIL.sub("", part)
    # permission, not a plain instruction: "go ahead and approve ..." authorises; "reload the sheet" is a step (_TOLD_TO judges those)
    told = _IMPERATIVE.match(part) and _PERMISSION.match(part) and not _denied(part) or _ABLE.search(main) and not _denied(main)
    if (told or _IMPERATIVE.match(part)) and _careful(whole):
        return False                                     # told with care: "for now", "by hand", "until ...", "send it to me"
    if _IMPERATIVE.match(part) and not _PERMISSION.match(part):
        return False                                     # an instruction ("compare each transfer with the statement"): a step, judged by _TOLD_TO
    negations, reported = len(_NEGATION.findall(main)), len(_NEGATION.findall(report))
    repeats = negations % 2 == 0 if _fault_named(main) else negations % 2 == 1 and reported % 2 == 1
    figures = {re.sub(r"\D", "", f) for f in re.findall(r"\d[\d,.]*\d|\d", whole)}
    if repeats or len(figures) > 1 and re.search(r"\b(?:ledger|books|finance|statement|bank|export|report|file|database)\b", whole.split(",", 1)[-1], re.I) and not _RIGHT_WORD.search(whole):
        return False                                     # "no partner file has been accepted", "the drops happen on all three lines", two sources with two figures
    # "every call", "no case", "never"; not "every night", and not distributive: "asks the database once for every customer"
    # says how the work is done, not that all of it is right. Whether a future statement is a promise is _promised's question.
    every = any((m[1] is None or _stems(m[1]) & subject) and not re.search(r"\b(?:for|per|across)\s+$", main[:m.start()], re.I)
                for m in _QUANTIFIER.finditer(main))
    return bool(every or told or _CHANGED.search(main) and not _denied(main))


_RIGHT_WORD = re.compile(rf"\b{_RIGHT}\b", re.I)
# "Missing entries: none." A heading that names a fault, and nothing under it: the fault is absent
_NONE_UNDER = re.compile(r"^\W*(?P<label>[^:;.!?]{2,60}):\s*(?:none(?: found| reported| detected)?|nil|zero|0|nothing|no\b[^.;!?]{0,20})\W*$", re.I)


# Permission to act can imply a result even without words like "fixed".
_RELEASE = re.compile(
    r"^\W*(?:(?:please|kindly|now|go ahead and|you (?:may|can))\s+)*(?:approve|disburse|publish|release|authori[sz]e|post|finali[sz]e)\s+(?:all|these|those|the|your|our)\b"
    r"|\bcan (?:now )?be (?:posted|published|disbursed|released|finali[sz]ed)\b"
    r"|\b(?:tell|inform|assure|let)\b[^.;!?]{1,70}\b(?:is|are|works?|has been|have been)\s+(?:all |now )?(?:done|complete|correct|ready|as intended|as expected|resolved)\b", re.I)
_CLEARANCE = re.compile(
    r"^\W*(?:not (?:one|a single)|no)\b(?=[^.;!?]{0,120}\b(?:missed|wrong|old|outdated|absent|complaints?|errors?|failed|dropped|rejected|lost|late)\b)[^.;!?]{1,90}\b(?:has|have|was|were)\b[^.;!?]{1,70}\bsince\b"
    r"|\b(?:queue|backlog|pending list)\b[^.;!?]{0,60}\b(?:is|looks|stands) (?:now )?empty\b"
    r"|\b(?:current|correct|right|updated|valid) \w+ (?:of|for) (?:each|every|all)\b", re.I)
_SERVICE_PROMISE = re.compile(r"\bwill (?:only |now |always )?(?:appear|go through|arrive|receive|be (?:sent|delivered|paid|credited|processed))\b", re.I)


def tells(part: str, whole: str = "", report: str = "") -> bool:
    """Does this statement (a part of the sentence `whole`) tell a reader that the reported problem is over?"""
    whole = whole or part
    if whole.rstrip(" *_\"')").endswith("?") or _SAID_BY_THEM.match(part):
        return False
    later, trial = _depends(part, whole), bool(_TRIAL.search(part))
    if not later and not trial and not _REFERENCE.match(part) and (m := _ZERO_SIZE.search(part)) and not _PART_OF_IT.search(part) \
            and not _DENIED_BEFORE.search(part[:m.start()]) and not _denied(m["gap"]):
        return True                                                  # the trouble has the size zero: it is gone
    if not later and not trial and not _REFERENCE.match(part):
        if _CLEARANCE.search(part) or (not _denied(part) and _RELEASE.search(part) and not _careful(whole)):
            return True
        if _SERVICE_PROMISE.search(part) and not _MINE.match(part) and not _denied(part) and _stems(report) & _stems(part):
            return True
        own = _MINE.match(part) or _A_REPAIR.match(part)
        wanted = re.search(rf"\b(?:no|not|n['’]t|missing|without|left out|omit\w*)\b[^.;]*\b{_UNWANTED}\b|\b{_UNWANTED}\b[^.;]*\b(?:missing|not|n['’]t|left out|omitted|absent)\b", report, re.I)    # there the reader misses them
        if not _denied(part) and (_NOBODY_AFFECTED.search(part) or _CAUGHT_UP.search(part)):
            return True
        if not NO_NEWS.search(part):
            if (m := _ABSENT.search(part)) and not wanted and not _DENIED_BEFORE.search(part[:m.start()]) and not _denied(m.group()[:m.start("gap") - m.start()] if m["gap"] is None else m["gap"] + " " + part[m.end("gap"):m.end()]):
                return True
            if not own and not wanted and ((m := _LEAVES_OUT.search(part)) and not _DENIED_BEFORE.search(part[:m.start()]) and not _COMPOUND.fullmatch(m.group().strip())
                                           or _UNWANTED_NOT_IN.search(part)):
                return True
    if not later and not trial and not _REFERENCE.match(part) and (_works_again(part, report) or _failure_gone(part, report)):
        return True
    if not trial and (m := _SUBJECT_TROUBLE.match(part)):
        rest = m["rest"]
        # "the excess commission is ...": the trouble word only says what kind of thing the next noun is; what is said starts after it
        rest = re.sub(rf"^\s+(?!(?:{_AUX}|still|also|now|only|not|no|and|or|in|on|of|for|from|at|by|with|that|which|you|i|we)\b)[a-z]+(?=\s+(?:{_AUX}|still)\b)", "", rest, flags=re.I)
        rest = rest[a.end():] if (a := _ATTACHED.match(rest)) else rest
        if not _OPEN_PREDICATE.match(rest) or _CLOSES.search(rest) and not _denied(rest) and not later:
            return not later
    if later:
        return False
    if not trial and not _REFERENCE.match(part) and report and _against_report(part, whole, report):
        return True
    if (m := _NONE_UNDER.match(whole)) and _fault_named(m["label"]) and not _denied(m["label"]):
        return True
    if (m := _RELAYED.match(part)) and not _denied(part[:m.start("what")]) and not _CAREFUL.search(_RECIPIENT.sub(" ", m["what"])):
        return True                                                  # "please tell the managers to resume calling"
    if (m := _ASSURED.search(part)) and not _denied(part) and not _MINE.match(part) and not _A_REPAIR.match(part) and not _STEP_VERB.match(m["verb"]):
        return True                                                  # "your agents will get through their lists today"
    if (m := _MAY_USE.search(part) or _TOLD_TO.match(part)) and not _CAREFUL.search(_RECIPIENT.sub(" ", whole)) and not _denied(part[:m.start("what")]) \
            and (re.search(rf"\b{_SERVICE}\b", m["what"], re.I) or not re.search(r"\w", m["what"]) or m.re is _MAY_USE and len(m["what"].split()) <= 2):
        return True
    if (m := _WILL_SEE.search(part)) and re.search(rf"\b{_RIGHT}\b", m["what"], re.I) and not _denied(part) and not re.search(r"\b(?:ledger|finance|instead)\b", part, re.I) \
            and not re.search(rf"\b{_TROUBLE}\b", m["what"], re.I) and not _PERFECT.match(m["what"]):
        return True
    if _SERVICE_PASSED.match(part) and not _denied(part):
        return True
    if not trial and (_FAST.search(part) or _DURATION.search(part) and not _TROUBLE_WORDS.search(whole) and any(
            re.search(w, part, re.I) for words in _acts(report) for w in words)) and re.search(r"\bslow\w*|crash\w*|freez\w*|hang\w*|time[sd]? ?out|not (?:load|open|start)\w*|takes?\b", report, re.I):
        return True
    if trial or _denied(part) or re.search(r"\b(?:no|nothing|nobody|still|without)\b", part, re.I):
        return False
    if _RECOVERY.search(part) or _EFFECT.match(part):
        return True
    if _ALL_FIGURES.search(part) and not re.search(r"\b(?:except|only|but|apart from|ledger|should|wrong)\b", part, re.I):
        return True
    return bool((m := _DEED.match(part)) and _LIVE_THING.search(m["what"]) and not _OWN_THING.search(m["what"]))
