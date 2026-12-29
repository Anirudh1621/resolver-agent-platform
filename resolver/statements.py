"""Which sentences may stand in a reply while the reported problem is not solved?

claims.py recognises many false statements ("the dashboard is fixed"), but nobody can list every way of saying that something works
again: "the numbers are spot on", "it caught up with the ledger", "we are in the clear". A true sentence added below such a
statement does not repair it, because the reader gets both. So for the requester the question is turned around. While the records
show no result, a statement stays only if it is clearly of a kind that says nothing about a result:

  * a question, a request, a greeting, a heading
  * what is still open, wrong, missing, refused or waiting
  * a plan, a condition, an aim, an expectation
  * what the agent itself did, looked at or intends to do
  * a step of the work (repair, test, review, ticket): claims.py compares those with the records
  * a finding: a figure, a cause, how something is calculated, or an observation that is limited to a part

Anything else is `unplaced`. The model is asked to say it differently, and if it does not, the sentence is taken out and the recorded
status is given instead (orchestrator._review_reply). This is the safe direction: an unusual but true sentence costs a rewrite. It is
not complete, because the kinds are recognised with English patterns, too: docs/LIMITATIONS.md says how many false sentences still pass.

The text is read statement by statement, so that a true part ("... although nothing was deployed") does not carry a false one. Two
kinds of words take the benefit of the doubt away from a finding: praise ("correct", "fine", "reliable") and change ("now", "again",
"no longer"), because a finding describes the fault, and only a result describes that it is over. Before any of this, outcomes.py
asks what a statement says: a harmless form does not excuse an outcome."""
import re

from resolver import outcomes

_THING = (r"(?:dashboards?|reports?|reporting|pages?|screens?|views?|exports?|files?|downloads?|services?|systems?|site|website|apps?|applications?|platform|tools?|features?|functions?|login|search|"
          r"figures?|numbers?|totals?|amounts?|sums?|values?|counts?|data|results?|metrics?|breakdowns?|collections?|messages?|reminders?|notifications?|calls?|dialer|calculations?|displays?|"
          r"issues?|problems?|errors?|bugs?|mismatch(?:es)?|discrepanc(?:y|ies)|differences?|gaps?|deviations?|faults?|sources?|(?:over|under)statement|troubles?|glitch(?:es)?|hiccups?|everything|things|all|it|they|this|that|these|those|you|everyone|everybody)")
_AUX = r"(?:is|are|was|were|am|be|been|has|have|had|do|does|did|will|would|can|could|should|shall|may|might|must|['’](?:s|re|ve|ll|m|d))"
_VERB = re.compile(rf"\b{_AUX}\b|\bn['’]t\b|\b(?:shows?|match(?:es)?|counts?|includes?|excludes?|uses?|needs?|agrees?|works?|runs?|reads?|looks?|sees?|saw|gets?|got|goes|went|makes?|made|gives?|gave|tells?|keeps?|kept|"
                   r"differs?|remains?|stays?|adds?|takes?|leaves?|left|finds?|found|came|comes|starts?|stops?|waits?|passes|fails?|requires?|reports?|records?|calculates?|falls?|fell|loads?|\w{3,}ed)\b", re.I)
_SUBJECT = r"(?:(?:the|this|that|these|those|your|our|my|its|all|both|every|each|no|a|an|some|any)\b|(?:i|we|you|it|they|he|she|there|nothing|nobody|none|everything|everyone|everybody|finance|engineering|compliance)\b)"
_HARD = re.compile(r"\s*(?:;|:(?=\s)|\s[–-]\s|—|…)\s*|,?\s*\b(?:but|although|though|while|whereas|because|however|yet(?= (?:the|it|this|we|i|you|they)\b)|even though)\b,?\s*", re.I)
_SOFT = re.compile(r",?\s+(?:and|so(?! that\b)|which)\s+|,\s+", re.I)
_FRAGMENT = re.compile(r"^\W*(?:on|in|for|at|from|since|during|until|till|by|with|without|across|within|per|under|over|between|after|before|once|if|when|whenever|unless|as|according|based|due|due to|given|compared|"
                       r"meanwhile|then|also|next|first|second|third|finally|currently|today|yesterday|e\.g\.|for example|such as|including|not|only|per|unfortunately|so far|in short|in addition|additionally|therefore|\d)\b", re.I)

# ---- words that take the benefit of the doubt away
_GOOD = re.compile(
    r"\b(?:did (?:the trick|its job|the job)|paid off|green|out of the (?:system|way|woods)|faithful(?:ly)?|truthful(?:ly)?|reality|one (?:voice|story)|is what (?:was|is|the|you|we)|nothing (?:\w+ )?(?:stands|speaks|stops|prevents|keeps|holds|hinders|argues|blocks)|correct(?:ly)?|right|accurate(?:ly)?|proper(?:ly)?|fine|good|great|perfect(?:ly)?|normal(?:ly)?|healthy|reliable|reliably|trust\w*|rel(?:y|ied)|safe(?:ly)?|spot on|in (?:order|shape|line|sync|step|agreement)|clean|"
    r"true|exact(?:ly)?|working|works|smooth(?:ly)?|identical|same|consistent|match(?:es|ed|ing)?|agrees?|align(?:s|ed)?|reconciles?d?|balances?|tall(?:y|ies)|coincides?|equals?|resolved|solved|fixed|sorted|settled|cured|repaired|"
    r"corrected|gone|over|vanished|disappeared|zero|0 (?:mismatch\w*|differences?|errors?)|as (?:expected|intended|designed|usual|before|planned|scheduled|promised|agreed)|(?:as|what|how|where|the way) (?:it|they|you|we|finance|everyone) (?:should|must|ought to|belongs?|wants?|needs?|expects?)|feel free|go ahead|adds? up(?! (?:all|the|every|payments))|(?:whole|full|entire) (?:amount|sum|total|picture|figure)|(?:put to|laid to) (?:bed|rest)|no (?:further|additional|other|more) \w+|well|ok(?:ay)?|cleared?|all clear|(?-i:[Ss]uccess\w*)|done|complete[d]?|finished|closed)\b", re.I)
_CHANGE = re.compile(r"\b(?:now|again|once more|once again|no longer|no more|any ?more|any longer|back|finally|at last|already|used to be|(?:cannot|can not|can['’]t) be seen|as of (?:now|today)|from (?:now|today|here) on|since (?:today|this morning|the (?:fix|repair|change|update)))\b", re.I)

# ---- the kinds
_QUESTION = re.compile(r"^\W*(?:(?:so|and|or|also|then|in that case|just to be sure|to be sure|one question|to continue)\b[\s,:-]*)*(?:has|have|had|is|are|was|were|did|does|do|can|could|would|will|should|shall|may|must|which|what|when|"
                       r"where|who|whom|whose|why|how|for (?:which|what)|on (?:which|what)|since when|in (?:which|what)|at (?:which|what)|by (?:which|what)|(?:is|are|do|does|did|was|were)n['’]t)\b", re.I)
_POLITE = re.compile(r"^\W*(?:(?:you(?:['’]re| are) (?:very |most )?welcome|thank(?:s| you)(?: \w+){0,8}|my pleasure|no problem|hello|hi|dear|understood(?: \w+)?|noted|sorry(?: \w+){0,6}|i apologi[sz]e(?: \w+){0,6}|"
                     r"good (?:morning|afternoon|evening)|(?:best|kind) regards|regards|have a (?:nice|good) \w+|happy to help|best|sincerely|resolver)\b[\s,!.–—-]*(?:[A-Z]\w+[\s,!.]*){0,2})+$", re.I)
_NAME_ONLY = re.compile(r"^\W*(?:(?:hi|hello|dear)\s+)?[A-Z]\w+(?: [A-Z]\w+)?\W*,?\W*$")
# says that a step is missing, that something is wrong, or that nobody knows yet
_NEGATED_STEP = (r"(?:deploy\w*|live|fix\w*|solv\w*|resolv\w*|chang\w*|verif\w*|prov(?:en|ed|es)|repair\w*|correct\w*|releas\w*|merg\w*|install\w*|pass\w*|confirm\w*|normal|recover\w*|restor\w*|reliabl\w*|over|finish\w*|done|gone|right|match\w*|agree\w*|"
                 r"approv\w*|review\w*|know\w*|sure|certain|clear|clarif\w*|reproduc\w*|find|found|tell|say|start\w*|show\w*|include\w*|count\w*|work\w*|open\w*|submit\w*|decid\w*|reconcil\w*|align\w*|accurate\w*|possible|able|complete\w*|answer\w*|load\w*|arriv\w*|sent|touch\w*|access|permission|read)")
_OPEN = re.compile(
    rf"\b(?:not(?! only\b)|n['’]t|never|cannot|unable|nobody|yet to|nothing|neither|nor)\b(?! wrong\b)[^.;!?]{{0,60}}\b{_NEGATED_STEP}\b|\bno (?!need|doubt|worries|longer|problems?|issues?|errors?|more|further|trace|mismatch|discrepanc|differences?|objections?|concerns?|one\b(?! has))(?:\w+ ){{1,6}}?"
    rf"(?:has|have|is|was|were|are|exists?|yet)\b|\bno (?:fix|repair|change|solution|answer|attempt|pull request|verified \w+|(?:code )?changes?|access|permission|match\w* \w+ (?:for|in))\b|\bno one has\b|\b(?:not|n['’]t) (?:\w+ )?yet\b|"
    r"\bstill (?:\w+ )?(?:wrong|open|incorrect|too|off|shows?|show|counts?|includes?|there|broken|unsolved|unresolved|differs?|exists?|affected|missing|unclear|unknown|"
    r"looking|working on|checking|investigating|waiting|with|needs?|pending|awaiting|comparing|under|in progress|to be|has to|have to|outstanding|low\w*|high\w*|(?!(?:works?|working|fine|good|right|correct|accurate|ok(?:ay)?|reliable|stable|up|running)\b)\w+s)\b|\b(?:awaiting|waiting for|waits for|pending|under review|up for review|in review|"
    r"unresolved|unsolved|outstanding|in progress|unverified|unproven|undecided|unclear|unknown|uncertain)\b|\b(?:failed|fails|rejected|refused|blocked|unchanged|unsuccessful|cut off|reopened|declined)\b|\bremain(?:s|ing)? (?:open|unclear|to be|wrong)\b|\bcould(?: not|n['’]t)\b", re.I)
# any other denial: only the denial of a fault ("does not occur", "no need to worry") is good news
_DENIED = re.compile(r"\b(?:do|does|did|is|are|was|were|has|have|had|could|can|would|will)(?: not|not|n['’]t)\b(?![^.;]*\b(?:wrong|occur\w*|happen\w*|appear\w*|problems?|issues?|errors?|mismatch\w*|discrepanc\w*|worry|worried|need|have to|any|anything|incorrect|differ\w*|fail\w*|only|too|affected|broken|gaps?|faults?|bugs?|deviations?|any longer|any ?more|"
                     r"bother\w*|trouble\w*|run into|come (?:up|back)|return|be seen|visible|exist|there)\b)", re.I)
_WRONG = re.compile(
    r"\b(?:has|have|had|shows?|contains?) (?:the |a |an |that |this |these )?(?:\w+ )?(?:fault|problem|bug|error|issue|mistake|gap|mismatch|defect)s?\b|\b(?:this|that|it|which) (?:is|was|looks like) (?:a|an|the) (?:[\w-]+ ){0,4}(?:fault|bug|problem|defect|error|mistake)\b(?! (?:of the past|less))|\btwo things go wrong\b|"
    r"(?<!nothing )\b(?:is|are|was|were|be|been|being|looks?|looked|remains?|stays?|seems?|appears?) (?:(?!no\b|not\b|never\b|nothing\b|longer\b)[\w.,%₹-]+ ){0,3}?(?:wrong(?:ly)?|incorrect(?:ly)?|inaccurate|broken|too (?:high|low|small|large|big|early|late|few|many|slow)|higher|lower|smaller|larger|missing|down|"
    r"affected|overstated|understated|inflated|left out|omitted|double[- ]?counted|(?:\w+ )?(?:twice|two times|three times|several times|more than once|repeatedly)|misattributed|off by|short)\b|\b(?:does|do|did|is|are|was|were)(?: not|n['’]t) (?:\w+ )?(?:match\w*|agree\w*|show\w*|count\w*|include\w*|reconcile\w*|filter\w*|convert\w*|appl\w*|correct|right|reliable|accurate|complete)\b|"
    r"\b(?:(?:root|likely|probable|possible|main|actual|real|known|second|other|underlying) )?causes?\b(?! for (?:concern|celebration|joy))|\b(?:caus(?:es|ed|ing)|result(?:s|ed|ing) in|leads? to|led to|leading to|explains?|explained|due to|the reason)\b|\b(?:appears?|shows?|listed|sent|counted|charged|booked|called|received?|gets?)\b[^.;,]{0,25} (?:twice|two times|three times|several times|more than once)\b|\b(?:crash(?:es|ed)?|freez(?:es|ing)|froze|hangs|hung|times out|timed out|rejects?|refus(?:es|ed)|breaks|broke|out of memory)\b|\b(?:more|less|higher|lower|fewer|greater|later|earlier|larger|smaller) than\b|\bdiffer(?:s|ed)? (?:from|by|on|in|for|because)\b|"
    r"\b(?:the|a|this|that|same|remaining) (?:\w+ )?(?:difference|discrepancy|mismatch|gap|error|problem|issue|fault|bug|deviation) (?:\w+ )?(?:is(?! (?:now |already |all )?(?:gone|over|zero|history|solved|closed|behind|a non|nothing|fixed|no ))|of|exists?|comes?|came|occurs?|happens?|appears?|affects?|started|between|in|on|for|when|where)\b(?![^.;,]*\b(?:is|are|has|have) (?:now |been |all )*(?:gone|over|history|vanished|disappeared|closed|zero|cleared|settled|eliminated|sorted))|"
    r"\b(?:wrong|incorrect|incorrectly|wrongly|inaccurate|mistakenly|instead of|rather than|falls? short|fell short|out of line|out of sync|double[- ]?count\w*|mismatch(?:ed|es)? (?:the|in|with|on|for|between)|overstat\w*|understat\w*)\b(?![^.;,]*\b(?:gone|over|history|vanished|disappeared|stopped|no longer|cleared|corrected|eliminated)\b)", re.I)
_GONE_WRONG = re.compile(r"\b(?:gone|vanished|disappeared|history|the past|used to be|no longer|any ?more|stopped(?: \w+ing\b|\W*$)|nothing wrong|no (?:trace|sign)|is left|are left|behind (?:us|you)|a thing of the past|cleared|eliminated|settled|sorted|closed|put right|non-issue|dealt with|taken care of|out of the way|(?:has|have|is|are) (?:\w+ )?(?:over|ended|resolved|solved|fixed|corrected))\b", re.I)
_PLAN = re.compile(r"\b(?:will|['’]ll|would|shall|going to|plan(?:s|ned)? to|intends? to|want(?:s|ed)? to|aims? to|meant to|supposed to|expected?|needs? to|has to|have to|must|next steps?|(?:is|are) to|to be (?:done|decided|checked|confirmed|reviewed|deployed|approved)|the (?:goal|aim|target|plan|idea)|propos(?:e|es|ed|al)|"
                   r"suggest(?:s|ed|ion)?|recommend(?:s|ed|ation)?|(?<!as )planned|intended|in order to|so that|hopes?|expects|expecting|due (?:by|on|at|before))\b", re.I)
_SHOULD = re.compile(r"(?<!as it )(?<!what it )(?<!how it )(?<!as they )(?<!what they )(?<!where it )(?<!where they )(?<!how they )(?<!way it )(?<!way they )\b(?:should|ought to|could|can|may|might)\b", re.I)
_CONDITION = re.compile(r"\b(?:if|unless|once(?! (?:more|again)\b)|until|till|as soon as|provided(?: that)?|assuming|whether|in case|when(?! (?:i|we) (?:looked|checked|compared|tested|opened))|whenever|depends? on)\b|"
                        r"^\W*before (?!we\b|i\b)|\b(?:after|before|with|following) (?:\w+ ){0,4}(?:deploy\w*|review\w*|approv\w*|merg\w*|releas\w*|repair|fix|confirmation|decision|answer|reply)\b", re.I)
_DOUBT = re.compile(r"\b(?:unclear|uncertain|not (?:sure|certain|clear|known)|do(?: not|n['’]t) know|no idea|cannot (?:say|tell|confirm)|can['’]t (?:say|tell|confirm))\b", re.I)
_REQUEST = re.compile(r"^\W*(?:(?:until then|meanwhile|in the meantime|for now|then|so|and|also|to \w+ [^,]*,|if (?:so|not|you|it|anything)\b[^,]*,)[\s,]*)*(?:please|kindly|let (?:me|us) know|tell (?:me|us)|send|reply|answer|write|use|avoid|check|compare|wait|note that|keep using|share|give (?:me|us)|look at|feel free to (?:reply|answer|write|ask|send|add|call|contact)|do not|don['’]t|confirm|you (?:can|may) (?:reply|answer|write|use the (?:ledger|finance)|verify|check|confirm|test|compare|review|follow|also (?:reply|send|write)))\b", re.I)
# "I compared ..." is work. "I confirmed that ..." only introduces a statement, which is then read for itself.
_I = r"^\W*(?:(?:so|also|then|and|today|yesterday|meanwhile|in addition|additionally|first|next|finally|now|as a next step|to (?:do|check|find) (?:this|that|out))\b[\s,]*)*(?:i|we|resolver|the (?:agent|platform))(?: am| are| was| were| have| has| had| will|['’](?:m|re|ve|ll|d))?(?: (?:now|also|already|just|still|then|therefore|so far|not|only|currently|again|carefully|independently|next|first|both|all|since|immediately|automatically|fully|officially|closely|\w+ly|been|be|going to|about to|continuing to|trying to|able to))*"
_INTRODUCES = re.compile(rf"{_I} (?:confirm(?:ed)?|find|found|see|saw|can(?: \w+ly)? (?:see|say|report|confirm|tell)|afraid|say|report(?:ed)?|glad to|happy to (?:say|report|share|confirm)|pleased to (?:say|report|share|confirm)|verified|noticed|think|believe|know|learn(?:ed|t)|understand|established|determined|concluded|discovered|"
                         r"see|note[d]?|expect|assume|assure you|promise|guarantee|glad|happy|pleased|sure|certain|confident|checked(?=,| and| that)|proud|delighted|relieved)\b(?: (?:to (?:say|report|confirm|share|tell you|inform you|announce)|out|you|that|from [^,.;]{2,40}? that|and|,))*", re.I)
_WORK = re.compile(
    rf"^\W*(?:investigating|preparing|proceeding|gathering|checking|comparing|looking|reviewing|collecting|continuing|starting|working on|waiting|escalating|asking|reproducing|analy[sz]ing|verifying|testing|reading)\b|"
    rf"{_I} (?:investigat\w+|compar\w+|check\w*|look\w*|trac\w+|measur\w+|read\w*|review\w*|analy[sz]\w+|record\w*|creat\w+|open(?:ed|ing)?|prepar\w+|propos\w+|draft\w*|run|ran|running|test(?:ed|ing)?|verif(?:y|ying|ied)|submit\w*|escalat\w+|hand(?:ed|ing)|pass(?:ed|ing)|send\w*|sent|"
    r"ask\w*|need\w*|want\w*|do(?: not|n['’]t)|did(?: not|n['’]t)|could(?: not|n['’]t)|cannot|can['’]t|suspect\w*|recommend\w*|suggest\w*|continu\w+|monitor\w*|follow\w*|keep\w*|kept|updat\w+|schedul\w+|classif\w+|link\w*|document\w*|collect(?:ed|ing)|request\w*|wait\w*|"
    r"shar\w+|explain\w*|reproduc\w+|tr(?:y|ying|ied)|us(?:e|ed|ing)|add(?:ed|ing)?|start\w*|work(?:ed|ing) (?:on|with|through|out)|coordinat\w+|notif\w+|plan\w*|stop\w*|report(?:ed|ing)? (?:to|back)|let you know|tell|told|inform\w*|get back|come back|return\w* to|report back|identif\w+|locat\w+|gather\w*|search\w*|"
    r"reach\w*|spent|spend|complet\w+ (?:my|the|our) (?:\w+ )?(?:investigation|analysis|comparison|check\w*|review|report)|finish\w* (?:my|the|our) (?:\w+ )?(?:investigation|analysis|comparison|check\w*|review)|flag\w*|initiat\w+|withdr[ae]w\w*|writ(?:e|ing|ten)|wrote|talk\w*|sp(?:eak|oke)\w*|contact\w*|received?|learn\w*|gather\w*|work(?:ed|ing)?(?=\W*$)|(?:have|got|obtained|took) [^.;]*\bfrom\b|attach\w*|summari[sz]\w+|calculat\w+|recalculat\w+|count\w*|quer(?:y|ied|ying)|exclud\w+|rul\w+ out|narrow\w*|sett?(?:ing)? up)\b", re.I)
_PROCESS = (r"(?:repairs?|fix(?:es)?|patch|corrections?|corrected \w+|changes?|attempts?|(?:fix |repair )?attempt #?\d+|tests?|test suite|suite|checks?|verification|outcome check|review|approval|pull requests?|repair requests?|PR(?:-\d+)?|AP-\d+|TKT-\d+|CF-\d+|D-\d+|tickets?|cases?|requests?|(?:investigation|test|bug|analysis) reports?|escalation|investigation|"
            r"analysis|classification|follow-?ups?|status|engineers?|engineering(?: team)?|deployment|root causes?|causes?|comparison|evidence|details|findings|decision|question)")
_STEP = re.compile(
    rf"^\W*(?:(?:the|this|that|your|our|my|a|an|all|both|any|another|one|its|full|new|existing|second|first|third|next|proposed|verified|prepared|corrected|code|outcome|regression|live|latest|current|possible|final|\w+ed)\b\s+)*(?:(?!{_VERB.pattern})[\w-]+\s+){{0,3}}?{_PROCESS}\b[^.;]*?\b(?:(?:is|are|was|were|has|have|been|be|being|now|also|already|currently|still|successfully|just)\s+)*"
    r"(?:open(?:ed)?|ready|passed|passes|pass|fail\w*|verified|tested|submitted|prepared|proposed|attached|assigned|created|linked|escalated|reviewed|merged|deployed|approved|needs?|goes|with|at|includes?|chang(?:es?|ed|ing)|corrects|removes?|adds?|excludes?|counts?|makes?|proves?|proven|covers?|contains?|describes?|requires?|"
    r"known|identified|found|located|recorded|scheduled|sent|handed|started|running|runs|stopp?(?:s|ed)?|restricts?|uses?|updates?|updated|aligns?|takes?|confirmed|confirms?|shows?|matched|matches|continu\w+|about|owns?|has it|decides?|looks? (?:at|into)|works? on|working on|ask(?:s|ed)?|investigat\w+|checks|checking|complete[d]?|finished|encounter\w*|"
    r"reference|bug|reached|completed|(?:a|an|the|one|two|three) \w+)\b", re.I)
_SET_DOWN = re.compile(r"^\W*(?:this|it|(?:your|the|both|these|this|all) (?:\w+ )?reports?|the (?:two|problem|issue)|everything (?:i|we)(?: have|['’]ve)? (?:found|did|know)[\w ]*?) (?:(?:is|are|was|were|has|have|been|now|also|already|therefore) )+(?:(?:classified|linked|escalated|sent|handed|recorded|assigned|registered)\b|(?:with|in|on|under|about|from) (?!order|shape|line|sync|step|agreement|track))", re.I)
_IT_PASSED = re.compile(r"^\W*(?:it|this|that|they)(?: has| have)?(?: also| then| already| now)? (?:passed|failed) (?:the|all|its|every|my|our|their|both)\b(?: \w+){0,3} (?:tests?|checks?|suite|verification)\b", re.I)
_BEGINS_STEP = re.compile(rf"^\W*(?:(?:the|this|your|our|my|that)\b\s+)?(?:case|issue|matter|topic|ticket|request|problem|story|chapter)\b", re.I)
_FIGURE = re.compile(r"\b(?:after|before|around|until|from|between) (?:midnight|noon|\d{1,2}(?::\d\d|\s?[ap]m\b))|(?:₹|\brs\.?|\binr)\s?\d|\b\d{1,3}(?:,\d{2,3})+(?:\.\d+)?\b|\b(?<![-/.])(?!0\b)(?!(?:19|20)\d\d\b)\d+(?:\.\d+)?\s?(?:%|days?|loans?|payments?|transactions?|hours?|minutes?|seconds?|calls?|messages?|rows?|customers?|cases?|portfolios?|lakhs?|crores?)\b|(?<![-/.\w])\d{3,}(?:\.\d+)?(?![-/\w])", re.I)
_MECHANISM = re.compile(
    r"\b(?:count(?:s|ed|ing)?|includ(?:e|es|ed|ing)|exclud(?:e|es|ed|ing)|us(?:e|es|ed|ing)|filter(?:s|ed|ing)?|calculat(?:e|es|ed|ing)|group(?:s|ed|ing)?|treat(?:s|ed|ing)?|ignor(?:e|es|ed|ing)|assign(?:s|ed|ing)?|attribut(?:e|es|ed|ing)|evaluat(?:e|es|ed|ing)|convert(?:s|ed|ing)?|sum(?:s|med|ming)?|"
    r"tak(?:e|es|ing)|leav(?:e|es|ing) out|left out|based on|defin(?:e|es|ed)|appl(?:y|ies|ied)|requir(?:e|es|ed)|mandat\w+|dictat\w+|record(?:s|ed)|fall(?:s|ing)?|fell|occurs?|occurred|happen(?:s|ed)?|affect(?:s|ed|ing)|means|refers|mov(?:es?|ed|ing)|shift(?:s|ed|ing)?|push(?:es|ed)?|ends? up|ended up|puts?|restrict\w*|quer(?:y|ies|ied|ying)|comput(?:e|es|ed|ing)|aggregat\w+|omit\w*|miss(?:es|ed)|"
    r"reports?|reported|says?|said|states?|stated|shows?|showed|displays?|displayed|reads?|starts?|started|begins?|ends?|depends?|skip(?:s|ped)?|rounds|rounded|rounding|book(?:s|ed)|post(?:s|ed)|adds?|added|received|compares?|compared|controls?|controlled|owns?|governs?|stores?|stored|comes? from|came from|(?:is|are|was|were) (?:taken|read|derived|joined) (?:in|from|by|as|with|at)|UTC|IST)\b", re.I)
# what a part of the service does, and with what: "the export loads the whole file into memory", "reminders are sent by a job at 10 am"
_HOW = re.compile(r"\b(?:loads?|sends?|writes?|asks?|points?|belongs?|runs?|calls?|creates?|picks?|checks?|keeps?|waits?|needs?|joins?|sorts?|lists?|copies|copied|fetch(?:es)?|(?:has|have)(?= (?:one|two|three|an?|no|its|their)\b)|gets?|(?:is|are) (?:\w+ed|sent|written|kept|run|built|made|set|part|a|an|the))\b[^.;:]*?\b(?:by|through|via|into|from|per|for (?:each|every)|to (?:the|a|another)|at \d|every|each|once per|of (?:the|a)|(?:one|two|three) \w+|an?|as|the whole|with)\b", re.I)
_REFERENCE = re.compile(r"^\W*(?:(?:the|your|our|this|that|both|only|per|in accordance with|according to)\b\s*)*(?:finance[- ])?(?:finance|ledgers?|books|policy|policies|POL-[\w-]+|reference|definitions?|rules?|source of truth|bank statements?|guidelines?|regulations?)\b", re.I)
_SCOPE = re.compile(r"\b(?:only|except|apart from|other than|some|most|several|many|(?:one|two|three|\d+) (?:of|out of|days?)|PL|BNPL|CC|UPI|cash|nach|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
                    r"\d{4}-\d\d-\d\d|monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekends?|last (?:week|month|year)|in the past|previously|smaller|shorter|other|older|(?:for|with|in|on|of|to) (?:a|one) single)\b", re.I)
_PAST_NAMED = re.compile(r"\b(?:BUG|PRD|CASE|LESSON)-", re.I)
_BY_DESIGN = re.compile(r"\b(?:by design|as designed|intentional\w*|on purpose|policy|rule|setting|configur\w*|allowed|permitted|limit\w*|not a (?:bug|defect|fault)|template|provider|consent|calling (?:window|hours)|access|permission)\b", re.I)
_IS_A_RULE = re.compile(r"^\W*(?:this|that|it) (?:is|was|comes from|follows from) (?:the|a|an|our|your|company|finance|compliance)\b[^.;!?]{0,40}\b(?:rules?|polic(?:y|ies)|settings?|limits?|definitions?|regulations?|guidelines?)\b", re.I)
_FIGURE_WORDS = {"figure", "number", "total", "amount", "sum", "value", "count", "data", "result", "metric", "collection", "calculation", "problem", "issue", "error", "bug", "mismatche", "mismatch", "difference", "gap"}
_OTHER_SOURCE = re.compile(r"^\W*(?:(?:the|your|our|this|that|a) )?(?:[\w-]+ ){0,2}?(exports?|files?|downloads?|spreadsheets?|statements?)\b(?: of the \w+)? (?:already |always |still )?(?:shows?|has|have|contains?|includes?|gives?|lists?|is|are)\b", re.I)
_TRIAL = re.compile(r"\b(?:in|on|with|for|against|using|inside) (?:the |a |an |my |our |this |its )*(?:\w+ )?(?:tests?|test (?:data|system|copy|run|environment)|preview|copy|sandbox|workspace|trial|simulation|snapshot|test suite)\b|\bcorrected (?:code|query|version|calculation)\b", re.I)
_YOU_GET = re.compile(r"\b(?:you|everyone|everybody|users|your team|we)(?: all)?(?: will|['’]ll| can| may| should| could)(?: \w+ly| now| again| also)* (?:see|find|get|have|rely|trust|count on|enjoy|notice|carry on|continue|go ahead|relax|work|open|use(?! the (?:ledger|finance)))\b", re.I)
_FINE_AGAIN = re.compile(r"\b(?:should|could|can|may|might|would)(?: \w+ly| now| all| again)* be (?:\w+ly |all |now )*(?:fine|good|ok(?:ay)?|right|correct|accurate|back|in (?:order|shape|line)|normal|sorted|fixed|solved|resolved|gone|over|trusted|relied on|used)\b", re.I)
_HEADING = re.compile(r"^\W*(?:\w[\w'’/&()-]*\W+){0,5}\w[\w'’/&()-]*\W*:\W*$")
_ASKED_HEADING = re.compile(r"^\W*(?:what|how|why|where|when|which)\b", re.I)    # "What was done:" only introduces what follows
# A plain word for the reported fault, not negated: such a part says that the problem is still there.
_STILL_BAD = re.compile(r"\b(?:slow(?:er)?|mismatch\w*|fail(?:s|ing|ed)?|errors?|wrong|incorrect|inaccurate|broken|missing|discrepanc\w+)\b", re.I)
_ABOUT_A_REPAIR = re.compile(r"\b(?:fix\w*|repair\w*|patch\w*|PR-\d+|pull request|correct\w*|resolv\w*|solv\w*|address\w*)\b", re.I)
_NEGATED = re.compile(r"\b(?:no|not|never|without|zero|none|nothing|nor)\b|n['’]t\b", re.I)
_LEAD = re.compile(r"^\W*(?:(?:meanwhile|however|currently|also|then|therefore|so far|unfortunately|in addition|additionally|moreover|further(?:more)?|as a result|similarly|likewise|specifically|in particular|separately|for now|at the moment|today|yesterday|next|first|second|finally|in short|overall)\b[\s,:]*|as (?:you|the requester)(?: \w+){1,3},\s*)+", re.I)
_PERSON = re.compile(r"^\W*(?:(?:the|a|an|your|our|my|one|another|some|no) (?:\w+ )?(?:colleagues?|persons?|teams?|customers?|borrowers?|managers?|requesters?|users?|agents?)|he|she|nobody|no one|someone|somebody|anyone|people)\b", re.I)
# Two kinds of fault description that name no fault word: a difference from something else ("the total above the ledger"),
# and two things taken for each other ("mixes up the house number and the postcode"). Only a finding while nothing is denied.
_DIFFERENT = re.compile(r"\b(?:(?:higher|lower|larger|smaller|bigger|greater|more|less|fewer) than|above|below|short of|out of line with|different from|differs? from) (?:the|a|an|its|their|what|\d)"
                        r"|\b(?:mix(?:es|ed|ing)? up|confus(?:es|ed|ing) (?:the|a|an|two|them|it)|transpos(?:es|ed|ing))\b", re.I)
_DENIES = re.compile(r"\b(?:not|no|never|nothing|none|neither|nor)\b|n['’]t\b", re.I)
_SAME_WAY = re.compile(r"\bsame (?:\w+ )?(?:calculation|cause|query|code|source|fault|problem|pattern|page|screen|day|way|reason|mistake|error|rule|loan|person)\b", re.I)
_REASON = re.compile(r",?\s+because\s+([^.;:!?]*)", re.I)
_PURPOSE = re.compile(r"(?<=\w)[\s,]+(?:so that|in order to)\b[^.;:!?]*", re.I)
# somebody's words repeated: what the reader said themselves, or what they expect
_YOUR_WORDS = re.compile(r"^\W*(?:as )?(?:you|the requester|the user|the customer|your (?:message|report|ticket|request))(?: have| has| had|['’]ve)? (?:\w+ly |also |first )?(?:wrote|writes?|said|says?|told|mention\w*|report(?:ed|s)?|asked?|asks|described?|describes|want(?:ed|s)?|need(?:ed|s)?|expect(?:ed|s)?|believed?|believes|thought|think|noticed|saw|see|raised|requested)\b", re.I)
_WRONG_NOW = re.compile(r"\b(?:is|are|looks?|remains?) (?:(?!no\b|not\b|never\b|nothing\b)\w+ ){0,2}?(?:wrong|incorrect|inaccurate|broken|too \w+|higher|lower|missing|down|off)\b|\b(?:does|do|is|are)(?: not|n['’]t)\b|\b(?:says|shows|suggests) otherwise\b|\b(?:counts?|includes?) (?:bounced|reversed|too)\b", re.I)
_LABEL = re.compile(r"^\W*(?:(?:the|my|our|your|a)\s+)?(?:status(?: update)?|progress(?: update)?|update|evidence|findings?|root causes?|causes?|next steps?|verification|classification|question|summary|result|background|investigation|impact|what \w[\w /']{0,40}|reference|example|note|fix(?: & verification)?|details|priority|requester|date|"
                    r"(?:payment |transaction )?(?:status(?:es)?|counts?)|timezone[\w ]*|channel breakdown|[\w ]{0,40}\b(?:bug|issue|error|problem|calculation|filter|offset))\W*$", re.I)


def _parts(sentence: str) -> list[str]:
    """The separate statements of a sentence. A part without a statement of its own ("on 9 December", "once it is deployed") stays with its neighbour."""
    out: list[str] = []
    for hard in (p for block in re.split(r"(?<=\w{3}[.!?])\s+", sentence) for p in _HARD.split(block) if p and re.search(r"\w", p)):
        start = 0
        for m in _SOFT.finditer(hard):
            right = hard[m.end():]
            if re.match(rf"\W*{_SUBJECT}", right, re.I) and _VERB.search(re.split(r",", right)[0]) and not _FRAGMENT.match(hard[start:m.start()]) and len(hard[start:m.start()].split()) > 1 \
                    and (_VERB.search(hard[start:m.start()]) or "," in m.group()):
                out.append(hard[start:m.start()])
                start = m.end()
        out.append(hard[start:])
    return out


def _placed(part: str, whole: str, by_design: bool, known_scope: set[str], report: str = "") -> bool:
    """Is this statement of a kind that says nothing about a result? `known_scope`: what the report itself is about, so naming it limits nothing."""
    part = _LEAD.sub("", part)
    if _YOUR_WORDS.match(part):
        return True
    if m := _INTRODUCES.match(part):
        rest = part[m.end():]
        if re.search(r"\bnot\b|n['’]t\b", m.group()):
            return True
        if len(re.findall(r"\w+", rest)) <= 1:
            return not _GOOD.search(rest)
        return _placed(rest, whole, by_design, known_scope, report)
    good, change = _GOOD.search(_SAME_WAY.sub(" ", part)), _CHANGE.search(part)
    if not good and not change and (_ELIDED.match(part) or _WH_NOTE.match(part) or len(part.split()) <= 4 and not _VERB.search(part) and not re.search(rf"\b{_THING}\b\W*\w|\w\W+{_THING}\b", part, re.I)):
        return True                                                  # what the agent did, or a few words that say nothing about the service
    if not good and not change and _DIFFERENT.search(part) and not _DENIES.search(part) and not _GONE_WRONG.search(part):
        return True                                                  # a difference or a mix-up: what is wrong, not that it is over
    if _INSTRUCTION.match(part) and not change and not _GOOD.search(re.sub(r"\bto \w+", " ", part)):
        return True
    if _REASSURES.search(part) and not re.match(r"^\W*(?:please|do not|don['’]t)\b", part, re.I):
        return bool(_CONDITION.search(whole))
    if _DOUBT.search(part) or _OPEN.search(part) or _DENIED.search(part):
        return True
    if _NONE_THERE.search(part) and not good and not change:
        return True                                                  # "I found no error in the logs": about one place, or nothing found yet
    if _WRONG.search(part) and not _GONE_WRONG.search(part):
        return True
    if _WORK.search(part) or _REQUEST.search(part):
        return True
    if _YOU_GET.search(part) or _FINE_AGAIN.search(part) and not _CONDITION.search(part):
        return bool(_CONDITION.search(whole)) and not re.match(r"^\W*refresh", whole, re.I)
    if _CONDITION.search(part) or _PLAN.search(part) and not re.search(r"\b(?:now|again|already|any longer|any ?more|from (?:now|today) on)\b", part, re.I):
        return True
    if _TRIAL.search(part) and not re.search(r"\b(?:live|production)\b", part, re.I):
        return True
    if _PAST_NAMED.search(part) or _SHOULD.search(part) and not change and not re.match(r"^\W*(?:it|this|that|these|all|everything|you|we)\b", part, re.I):
        return True
    if _SET_DOWN.match(part) or _IT_PASSED.match(part) or _STEP.search(part) and not (_BEGINS_STEP.search(part) and re.search(r"\b(?:is|are|was|been|now) (?:\w+ )?(?:closed|complete[d]?|finished|matched)\b", part, re.I)):
        return True
    if (_FIGURE.search(part) or _COUNT.search(part) and not good and not change) and not _GONE_WRONG.search(part) and not re.search(r"\b(?:gap|difference|mismatch\w*)\b[^.;]*\b(?:zero|0)\b", part, re.I):
        return True
    if _REFERENCE.search(part) and not change and not re.search(r"\b(?:dashboards?|you|both|screens?|pages?|we)\b", part, re.I):
        return True
    if by_design and _BY_DESIGN.search(part) and not change or _IS_A_RULE.match(part) and not good and not change:
        return True
    if _PERSON.match(part) and not good and not change:
        return True
    limits = {m.group().lower() for m in _SCOPE.finditer(part)} - known_scope | ({"a part named by its own qualifier"} if outcomes.limited_subject(part, report) else set())
    if change or good and not limits:
        return False
    return bool(limits or _MECHANISM.search(part) or _HOW.search(part) and not re.search(r"\b(?:being|been|received?|receives|arrives?|reach(?:es)?|(?:has|have) (?:\w+ed|found|come|gone|risen|fallen|\w+en))\b", part, re.I))


# a count of things: "in 12 files", "37 skipped transactions"
_COUNT = re.compile(r"(?<![-/.\w])(?!0\b)\d+(?:,\d+)* (?:[a-z]+ )?[a-z]{3,}s\b", re.I)
# the rest of the thing, set against a part: "the long ones", "the others", "the rest"
_THE_REST = re.compile(r"^\W*(?:the|all the)\s+(?:(?:[a-z]+\s+)?ones|others|rest|remaining\b[\w ]*)\b", re.I)


def _split_in_two(parts: list[str], report: str) -> bool:
    """A part of the reported thing that works, and the rest that does not: "Short recordings play, the long ones do not".
    The first part names its part with a word that the report does not use, the second says the fault is there for the rest."""
    if len(parts) != 2 or not _THE_REST.match(parts[1]) or _CHANGE.search(" ".join(parts)) or _GOOD.search(parts[0]):
        return False
    rest_denied = outcomes._denied(parts[1]) or _WRONG.search(parts[1]) and not _GONE_WRONG.search(parts[1])
    first = re.findall(r"[a-z]+", parts[0].lower())
    return bool(rest_denied and first and outcomes._stems(first[0]) - outcomes._stems(report) and outcomes._stems(parts[0]) & outcomes._stems(report))


# "Reload the sheet", "Then ask the manager ...": an instruction. Its first word is a plain verb, so no article, pronoun, preposition, past form or noun phrase.
_INSTRUCTION = re.compile(
    r"^\W*(?:\d+[.)]\s*)?(?:(?:first|then|next|finally|also|now|and|or|afterwards|after that|if needed|\w+ly)\b[\s,]*)*"
    r"(?!(?:the|this|that|these|those|both|all|each|every|some|any|no|not|it|i|we|you|he|she|they|there|here|what|which|who|how|why|when|where|with|without|for|from|in|on|at|by|to|of|off|after|before|since|"
    r"until|during|despite|under|over|between|through|like|unlike|as|if|once|because|although|though|while|than|per|via|about|across|within|along|given|beyond|is|are|was|were|has|have|had|does|do|did|will|would|"
    r"can|could|may|might|shall|should|must|enjoy|relax|rest|trust|forget|celebrate|welcome|rely|consider|nothing|everything|half|not only|only|even|just|such|same)\b)"
    r"(?!\w+(?:ed|ing|s)\b)(?:double-)?[a-z]+(?: (?:up|down|in|out|on|to|for|at|again))? (?:the|a|an|your|our|each|every|all|this|that|these|those|both|any|one|it|them|me|us|another)\b", re.I)
# the agent's own work with "I" left out: "Narrowed it down."
# "no need to check", "I would not worry", "your numbers can go into the report": tells the reader to rely on the service
_REASSURES = re.compile(
    r"\b(?:no (?:need|reason) (?:for \w+ )?to|(?:have|has|needs|do|does)(?: not|n['’]t)(?: need| have)? to|(?:should|would|need)(?: not|n['’]t)|(?:nobody|no one) (?:has|needs) to|no longer (?:need|have|has) to|can stop) (?:\w+ly )?(?:worry\w*|fear|be (?:concerned|worried)|(?:double-|re-?)?check\w*|compar\w+|correct\w*|verify\w*|reconcil\w+)\b|"
    r"^\W*(?:your|the|these|those|all) (?:\w+ ){1,3}can (?:\w+ )?(?:go|be (?:used|sent|shared|filed|reported|published|quoted))\b|\b(?:will|can)(?: not|not) (?:\w+ )?(?:trouble|bother|disturb)\b|\bcan (?:\w+ )?(?:use|open|read|present|share|quote|send) (?:the|this|these|your) (?:\w+ )?(?:page|dashboard|figures?|numbers?|totals?|screen)\b", re.I)
_NONE_THERE = re.compile(r"(?:\b(?:found|find|see|saw|detected|there (?:is|are|was|were)|(?:has|have|had|shows?|contains?)) |^\W*)no (?:\w+ )?(?:issues?|problems?|errors?|bugs?|warnings?|failures?|faults?|differences?|gaps?|mismatch(?:es)?)\b"
                         r"[^.;]*\b(?:in|on|at|from|for|among|between|during) (?:the |your |our |its |these |those )?(?:\w+ )?(?:logs?|code|exports?|tests?|database|query|history|records?|files?|jobs?|settings?|configuration)\b", re.I)
_ELIDED = re.compile(r"^\W*(?:narrowed|checked|compared|looked|searched|traced|reproduced|measured|identified|reviewed|analy[sz]ed|read|collected|asked|started|queried|tested|listed|noted|found)\b", re.I)
_WH_NOTE = re.compile(r"^\W*(?:what|how|where|why|when|who|which)\b[^.!?]{0,80}\W*$", re.I)


def other_script(text: str) -> bool:
    """Mostly not written in Latin letters. The rules here are English and cannot judge it."""
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(ord(c) > 0x24F for c in letters) * 2 > len(letters)


def has_verb(text: str) -> bool:
    return bool(_VERB.search(text))


def asks(text: str) -> bool:
    """A question, also one that is noted down without its question mark."""
    return bool(_QUESTION.match(text) and not re.match(r"^\W*(?:is|are|was|were|has|have|had|do|does|did)\b(?!.*\?)", text, re.I) or re.match(r"^\W*(?:whether|if)\b", text, re.I))


def tells_outcome(sentence: str, *, report: str = "") -> bool:
    """Does any statement of the sentence tell an outcome (outcomes.py)? For cases where it is not known yet that something is wrong."""
    sent = sentence.strip()
    return not other_script(sent) and any(outcomes.tells(p, sent, report) for p in _parts(_PURPOSE.sub("", sent)) if not _POLITE.match(p))


def unplaced(sentence: str, *, report: str = "", by_design: bool = False) -> bool:
    """True if a reader may take from this sentence that the problem is over, or if it is not clear what it says about that."""
    sent = sentence.strip()
    if re.match(r"^\W*here (?:is|are|comes?)\b", sent, re.I) and not _GOOD.search(sent):
        return False
    if not re.search(r"[^\W\d_]", sent) or other_script(sent) or re.match(r"^\W*(?:ok(?:ay)?|sure|got it)\W*$", sent, re.I) or _HEADING.match(sent) and (_ASKED_HEADING.match(sent) or not (_VERB.search(sent) and (_GOOD.search(sent) or _CHANGE.search(sent)))) or _NAME_ONLY.match(sent) and not _GOOD.search(sent) or _POLITE.match(sent):
        return False
    asks = sent.rstrip(" *_\"')").endswith("?")
    if asks and _QUESTION.match(sent):
        return False
    known = {w.lower() for w in _SCOPE.findall(report)}
    if asks and (last := re.match(r"^([^:;.!?]{1,30})[:;.!]\s+(\S.*)$", sent)) and _QUESTION.match(last[2]) and not _VERB.search(last[1]) and not _GOOD.search(last[1]):
        return False                                                 # "Back online: which date do you mean?"
    text = _REASON.sub(lambda m: m.group() if _GOOD.search(m[1]) or _CHANGE.search(m[1]) else "", _PURPOSE.sub("", sent))   # a reason without praise only explains
    parts = _parts(text)
    if _split_in_two(parts, report):
        return False                              # "Short recordings play, the long ones do not": a finding about which part fails
    # Each statement is judged by itself, and first by what it says: a true part ("but the dashboard is still wrong") does not take
    # back a false one ("the difference is down to zero"). The exceptions below are for findings, not for outcomes.
    if any(outcomes.tells(p, sent, report) for p in parts if not (asks and _QUESTION.match(p)) and not _POLITE.match(p) and not (_LABEL.match(p) and len(parts) > 1)):
        return True
    about = {w.lower().rstrip("s") for w in re.findall(rf"\b{_THING}\b", report, re.I)} - {"it", "thi", "that", "thing", "all", "everything"}
    source = _OTHER_SOURCE.match(sent)
    places = about - _FIGURE_WORDS
    if source and places and source[1].lower().rstrip("s") not in places and not any(re.search(rf"\b{w}s?\b", sent, re.I) for w in places) \
            and not re.search(r"\b(?:now|again|no longer|back|both|any ?more|dashboards?|pages?|screens?)\b", sent, re.I):
        return False                              # "the export shows the full total": another place to look, not the one that was reported
    if len(parts) > 1 and any(_WRONG_NOW.search(p) and not _GONE_WRONG.search(p) and (not about or re.search(r"\b(?:its?|they|them|total|totals)\b", p, re.I) or any(w in p.lower() for w in about))
                              for p in parts[1:]):
        return False                              # "the export is right, but the dashboard is not": a finding about a part, and the reported fault is still there
    fine, doubtful = 0, 0
    for i, part in enumerate(parts):
        if asks and _QUESTION.match(part):
            fine += 1
        elif _LABEL.match(part) and len(parts) > 1 or _POLITE.match(part):
            continue
        elif outcomes.tells(part, sent, report):
            return True
        elif _placed(part, sent, by_design, known, report):
            fine += 1
        elif _STILL_BAD.search(part) and not _NEGATED.search(part) and not _GONE_WRONG.search(part) and not _CHANGE.search(part) \
                and not _ABOUT_A_REPAIR.search(part):
            fine += 1            # "the dialer is very slow", "amounts mismatched": the problem is there, nobody can read it as over
        elif _GOOD.search(part) or _CHANGE.search(part) or not _FRAGMENT.match(part) and re.match(rf"\W*(?:(?:the|your|our|my|this|that|these|those|all|both)\s+)*(?:(?!{_VERB.pattern}|who\b)[\w-]+ ){{0,3}}?{_THING}\b", part, re.I) and len(part.split()) > 2:
            return True
        else:
            doubtful += 1        # says nothing by itself: judged by its neighbours
    return doubtful > 0 and not fine


# ---- consent and statements of other people

# What may be said about a department without a record of its own: what it still has to do, was asked to do, or is responsible for.
_NEUTRAL = re.compile(
    r"^\W*(?:\([^)]*\)\W*)?(?:(?:team|department|lead|officer|manager|controller)\b\s*)?(?:(?:\w+ly|now|also|already|then|still|therefore|first|both|all|and \w+|or \w+|,)\s+)*(?:will|would|must|has to|have to|had to|needs?|should|can|could|may|might|"
    r"(?:is|are|was|were|has been|have been|being|has now been|has already been)(?: \w+ly| now| also| already| still| therefore)* (?:to|being|responsible|the|an?|in charge|needed|required|asked|told|notified|informed|contacted|involved|reviewing|checking|looking|working|waiting|not|still|named|listed|assigned|invited|added|owner|on (?:this|the) case)|"
    r"(?:has|have|had|does|do|did|is|are|was|were)(?: not|n['’]t)|has no(?:t| access| record)|decides?|owns?|controls?|requires?|reviews?|uses?|defines?|counts?|treats?|expects?|wants?|asks?|asked|takes?|gets?|sees?|handles?|looks? (?:at|into)|works?|reads?|records?|received? (?:the|your|this|my|a|an)|got (?:the|your|this|my|a|an)|"
    r"rejected|refused|declined|cannot|figures?|numbers?|reports?|people|staff|side|has (?:the|this|your) (?:case|ticket|request|report|question)|has (?:it|this)(?= now\b|\W*(?:$|\())|disagrees?|objects|raised|reported|benefits?|depends?|relies|rely|spends?|saves?)\b", re.I)


# a consent that is only predicted reads like one that was given
_WOULD_AGREE = re.compile(r"^\W*(?:will|would|can|could)(?: \w+ly| also| all)* (?:sign (?:it |this |them )?off|approve|agree|accept|support|welcome|endorse|be (?:\w+ly )?(?:happy|fine|ok(?:ay)?|on board)|have no)\b", re.I)


def speaks_for(sentence: str, name: str) -> bool:
    """Does the sentence say something for this department or person that they would have to have said or done themselves? ("Finance is on board")"""
    sent = sentence.strip()
    if sent.rstrip(" *_\"')").endswith("?") and _QUESTION.match(sent):
        return False
    for part in _parts(_PURPOSE.sub("", sent)):
        m = re.match(rf"^\W*(?:(?:now|also|so far|meanwhile|and|both|the|an?|our|your|good news)\b[\s,:]*)*{re.escape(name)}(?!\w|['’]s? (?:ledger|policy|figures?|numbers?|rules?))", part, re.I)
        if m and re.search(r"\w", part[m.end():]) and (not _NEUTRAL.match(part[m.end():]) or _WOULD_AGREE.match(part[m.end():])) and not _CONDITION.search(sent) and not _OPEN.search(part) and not re.match(r"\s*:", part[m.end():]):
            return True
    return False
