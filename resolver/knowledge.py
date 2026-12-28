"""Knowledge store: product docs, policies, past bugs, historical PRDs, resolved cases and
lessons learned from human feedback.

Retrieval is hybrid and runs in pure Python (no vector database, no extra infrastructure):

  1. Lexical ranking with BM25 (length-normalised term weighting; good for exact policy ids and jargon).
  2. Optional semantic ranking with embedding cosine similarity (catches paraphrases such as
     "calls blocked in the evening" vs "permitted calling window"). See resolver/embeddings.py.
  3. Reciprocal Rank Fusion (RRF) merges the rankings without having to calibrate their scores.
  4. Governance adjustments: authoritative items get a small boost, superseded items are demoted but still
     returned (flagged), so the agent can say which source it relied on (policy > human lesson > doc > case).

`score` stays a TF-IDF cosine in [0, 1] (adjusted for authority/status): it is comparable across queries, so the
callers' relevance thresholds keep their meaning. `relevance` is the fused score normalised to the best hit.
"""
import json
import math
import re
from collections import Counter
from pathlib import Path

from resolver import config, db, embeddings

STOP = set("""a an the and or of to in on for is are was were be been it this that with as at by from
not no yes we our you your they their i me my can could should would will shall do does did have has
had but if then so than too very just also into about over after before when what which who how why
there here all any some more most other such only own same up down out off again further once""".split())

AUTHORITY = {"policy": 4, "lesson": 3, "doc": 2, "prd": 2, "past_bug": 2, "case_resolution": 1}
RRF_K = 60
DUPLICATE_THRESHOLD = 0.3
PREVIEW = 1500   # characters of an item in a search result; item() gives all of it
MATCHED = 1500   # characters of a solution that count for similarity: a long one must not hide that two problems are the same


def tokenize(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for t in toks:
        if t in STOP or len(t) < 2:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if len(t) > 4 and t.endswith(suf):
                t = t[: -len(suf)]
                break
        out.append(t)
    return out


class _Corpus:
    """Term statistics for one ranking call (the corpus is small, so this is rebuilt per query)."""

    def __init__(self, docs: list[tuple[str, str]]):
        self.ids = [d for d, _ in docs]
        self.counts = {d: Counter(tokenize(text)) for d, text in docs}
        self.lengths = {d: sum(c.values()) for d, c in self.counts.items()}
        self.n = len(docs)
        self.avg_len = (sum(self.lengths.values()) / self.n) if self.n else 0
        self.df = Counter()
        for c in self.counts.values():
            self.df.update(c.keys())

    def idf(self, term: str) -> float:
        return math.log((self.n + 1) / (self.df.get(term, 0) + 1)) + 1

    def cosine(self, query_counts: Counter) -> dict[str, float]:
        def vec(counts):
            return {t: (1 + math.log(c)) * self.idf(t) for t, c in counts.items()}
        qv = vec(query_counts)
        qn = math.sqrt(sum(v * v for v in qv.values())) or 1.0
        out = {}
        for doc_id, counts in self.counts.items():
            dv = vec(counts)
            dot = sum(qv[t] * dv[t] for t in qv if t in dv)
            if dot > 0:
                out[doc_id] = dot / (qn * (math.sqrt(sum(v * v for v in dv.values())) or 1.0))
        return out

    def bm25(self, query_terms: list[str], k1: float = 1.5, b: float = 0.75) -> dict[str, float]:
        out = {}
        for doc_id, counts in self.counts.items():
            s = 0.0
            for t in set(query_terms):
                f = counts.get(t, 0)
                if not f:
                    continue
                idf = math.log(1 + (self.n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * self.lengths[doc_id] / (self.avg_len or 1)))
            if s > 0:
                out[doc_id] = s
        return out


def _tfidf_rank(query: str, docs: list[tuple[str, str]], k: int) -> list[tuple[str, float]]:
    """docs: [(id, text)] -> top-k [(id, cosine)]"""
    if not docs:
        return []
    scored = sorted(_Corpus(docs).cosine(Counter(tokenize(query))).items(), key=lambda x: -x[1])
    return scored[:k]


def _ranks(scores: dict[str, float]) -> dict[str, int]:
    return {doc_id: i + 1 for i, (doc_id, _) in enumerate(sorted(scores.items(), key=lambda x: -x[1]))}


def rrf(*rankings: dict[str, int], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal Rank Fusion: sum of 1 / (k + rank) over every ranking a document appears in."""
    fused: dict[str, float] = {}
    for ranking in rankings:
        for doc_id, rank in ranking.items():
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)
    return fused


# ------------------------------------------------------------------ loading

def _parse_front_matter(text: str) -> tuple[dict, str]:
    meta = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].strip().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
            text = text[end + 4:].lstrip("\n")
    return meta, text


def load_knowledge_base(kb_dir: Path | None = None) -> int:
    """(Re)load markdown documents from knowledge_base/. Items learned at runtime are kept."""
    kb_dir = kb_dir or config.settings.kb_dir
    rows = []
    for path in sorted(kb_dir.rglob("*.md")):
        meta, body = _parse_front_matter(path.read_text(encoding="utf-8"))
        kind = meta.get("kind", "doc")
        title_match = re.search(r"^# (.+)$", body, re.M)
        title = meta.get("title") or (title_match.group(1).strip() if title_match else path.stem)
        rows.append({
            "id": meta.get("id", path.stem), "kind": kind, "title": title, "content": body.strip(),
            "source": f"kb:{path.relative_to(kb_dir).as_posix()}",
            "authority": int(meta.get("authority", AUTHORITY.get(kind, 2))),
            "status": meta.get("status", "active"), "superseded_by": meta.get("superseded_by"),
            "updated_at": meta.get("updated", db.now()[:10]),
            "meta": json.dumps(meta),
        })
    with db.tx():  # in one step: another process that starts now waits, and no reader sees an empty knowledge base
        db.execute("DELETE FROM knowledge WHERE source LIKE 'kb:%'")
        for row in rows:
            db.insert("knowledge", row)
    return len(rows)


def add_item(item_id: str, kind: str, title: str, content: str, source: str) -> None:
    db.execute("INSERT OR REPLACE INTO knowledge (id, kind, title, content, source, authority, status, updated_at) "
               "VALUES (?,?,?,?,?,?, 'active', ?)",
               (item_id, kind, title, content, source, AUTHORITY.get(kind, 2), db.now()[:10]))


# ------------------------------------------------------------------ shortening, never silently

def excerpt(text: str, limit: int, ends: bool = True) -> str:
    """At most `limit` characters. What is missing is said in its place, and the end stays, because a solution often closes
    with the decisive step. ends=False keeps only the beginning."""
    if len(text) <= limit:
        return text
    room = limit - 38  # for the note about the gap
    head = re.sub(r"\s\S{0,30}$", "", text[:room * 3 // 5 if ends else room])  # whole words, if they are not extremely long
    tail = re.sub(r"^\S{0,30}\s", "", text[len(text) - (room - len(head)):]) if ends else ""
    return f"{head} [... {len(text) - len(head) - len(tail)} characters left out ...] {tail}".rstrip()


def ending(text: str, limit: int) -> str:
    """The last part of a long output (that is where a run says why it failed), and how much came before it."""
    if len(text) <= limit:
        return text
    tail = text[len(text) - (limit - 60):]  # room for the note
    return f"[... {len(text) - len(tail)} earlier characters left out ...]\n{tail}"


def preview(item: dict, limit: int = PREVIEW) -> str:
    """The content of an item in at most `limit` characters. A solved case keeps its solution, however long the problem was described."""
    text = item["content"]
    problem, mark, solution = text.partition("\nResolution: ")
    if len(text) <= limit or item["kind"] != "case_resolution" or not mark:
        return excerpt(text, limit, ends=item["kind"] in ("case_resolution", "lesson", "past_bug"))
    room = limit - len(mark)
    problem = excerpt(problem, max(room // 3, room - len(solution)))
    return problem + mark + excerpt(solution, room - len(problem))


def item(item_id: str, allow=None) -> dict | None:
    """One complete item, or None if it does not exist or the reader may not see it."""
    if db.fault_enabled("kb_unavailable"):
        raise RuntimeError("knowledge store unavailable (injected fault)")
    row = db.q1("SELECT * FROM knowledge WHERE id=? COLLATE NOCASE", (item_id,))
    return row if row and (allow is None or allow(row)) else None


# ------------------------------------------------------------------ search

def search(query: str, kinds: list[str] | None = None, k: int = 5, use_semantic: bool = True,
           allow=None, chars: int | None = PREVIEW) -> list[dict]:
    """Hybrid search. `allow(row) -> bool` removes items the reader may not see *before* ranking (see access.py).
    `chars`: how much of each item is returned (None: all of it)."""
    if db.fault_enabled("kb_unavailable"):
        raise RuntimeError("knowledge store unavailable (injected fault)")
    rows = db.q("SELECT * FROM knowledge")
    if kinds:
        rows = [r for r in rows if r["kind"] in kinds]
    if allow is not None:
        rows = [r for r in rows if allow(r)]
    if not rows or not query.strip():
        return []
    by_id = {r["id"]: r for r in rows}
    texts = [(r["id"], f"{r['title']} {r['title']} {r['content']}") for r in rows]
    corpus = _Corpus(texts)
    q_terms = tokenize(query)
    cosine = corpus.cosine(Counter(q_terms))
    bm25 = corpus.bm25(q_terms)
    lexical_ranks = _ranks(bm25)

    semantic: dict[str, float] = {}
    if use_semantic and embeddings.enabled():
        qv = embeddings.query_vector(query)
        dv = embeddings.document_vectors(texts) if qv else None
        if qv and dv:
            semantic = {doc_id: embeddings.cosine(qv, vec) for doc_id, vec in dv.items()}
            # only the closest neighbours carry signal; a long tail of weak matches would just add noise
            semantic = dict(sorted(semantic.items(), key=lambda x: -x[1])[: max(k * 2, 8)])
    semantic_ranks = _ranks(semantic)

    fused = rrf(lexical_ranks, semantic_ranks) if semantic_ranks else rrf(lexical_ranks)
    q_set = set(q_terms)
    results = []
    for doc_id, fscore in fused.items():
        r = by_id[doc_id]
        # small boost for authoritative, active knowledge; superseded items are demoted but still visible
        governance = (1 + 0.05 * r["authority"]) * (0.6 if r["status"] != "active" else 1.0)
        results.append({
            "id": r["id"], "kind": r["kind"], "title": r["title"], "status": r["status"],
            "superseded_by": r["superseded_by"], "authority": r["authority"], "updated": r["updated_at"],
            "source": r["source"], "score": round(cosine.get(doc_id, 0.0) * governance, 3),
            "_rank": fscore * governance,
            "signals": {"lexical_rank": lexical_ranks.get(doc_id), "bm25": round(bm25.get(doc_id, 0.0), 3),
                        "semantic_rank": semantic_ranks.get(doc_id),
                        "semantic": round(semantic[doc_id], 3) if doc_id in semantic else None,
                        "matched_terms": sorted(q_set & set(corpus.counts[doc_id]))[:12]},
            "content": r["content"] if chars is None else preview(r, chars),
        })
    results.sort(key=lambda x: -x["_rank"])
    top = results[0]["_rank"] if results else 1.0
    for res in results:
        res["relevance"] = round(res.pop("_rank") / top, 3)
    return results[:k]


def as_reported(case: dict) -> str:
    """The words a case was created with (its title is the first line). Unlike title and summary, the agent cannot change them."""
    return f"{case['description'].split(chr(10))[0][:80]} {case['description']}"


def similar_cases(text: str, exclude_case_id: int | None = None, k: int | None = 4, allow=None,
                  hidden: str = "drop", original: bool = False) -> list[dict]:
    """Duplicate / recurring-issue detection. Similarity is TF-IDF cosine over each case's request, summary and
    resolution, so the threshold is stable and explainable; `likely_duplicate` marks strong matches and
    `matched_terms` shows why. The agent still decides (mark_duplicate) and must explain its reasoning.

    `allow(case) -> bool` says which cases the reader may see. Others are dropped (`hidden='drop'`), or listed
    without any of their content (`hidden='redact'`: id, status and similarity only) so the agent can still link a
    duplicate without learning, or repeating, what another requester wrote.

    Labelled example cases and real work never match each other: a real report must not end as a duplicate of a demo.

    `original`: compare the reports as they were written, without what the agent added later. k=None: all of them."""
    cases = db.q("SELECT id, title, description, summary, status, classification, resolution, requester_id, "
                 "participants FROM cases WHERE is_example = COALESCE((SELECT is_example FROM cases WHERE id=?), 0)",
                 (exclude_case_id,))
    if allow is not None and hidden == "drop":
        cases = [c for c in cases if c["id"] == exclude_case_id or allow(c)]
    docs = [(str(c["id"]), as_reported(c) if original else f"{c['title']} {c['description']} {c['summary']} {c['resolution'][:MATCHED]}")
            for c in cases if c["id"] != exclude_case_id]
    if not docs:
        return []
    by_id = {str(c["id"]): c for c in cases}
    corpus = _Corpus(docs)
    q_terms = tokenize(text)
    scored = sorted(corpus.cosine(Counter(q_terms)).items(), key=lambda x: -x[1])[:k]
    out = []
    for cid, score in scored:
        if score < 0.12:
            continue
        c = by_id[cid]
        if allow is not None and not allow(c):  # hidden == 'redact'
            out.append({"case_id": c["id"], "confidential": True, "status": c["status"], "score": round(score, 3),
                        "likely_duplicate": score >= DUPLICATE_THRESHOLD,
                        "note": "another requester's case: its details are confidential"})
            continue
        out.append({"case_id": c["id"], "title": c["title"], "status": c["status"],
                    "category": (c["classification"] or {}).get("category"), "score": round(score, 3),
                    "likely_duplicate": score >= DUPLICATE_THRESHOLD,
                    "matched_terms": sorted(set(q_terms) & set(corpus.counts[cid]))[:10],
                    "summary": (c["summary"] or c["description"])[:300], "resolution": excerpt(c["resolution"], 300) if c["status"] == "resolved" else ""})
    return out
