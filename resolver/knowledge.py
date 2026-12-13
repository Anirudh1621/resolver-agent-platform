"""Knowledge store: product docs, policies, past bugs, historical PRDs, resolved cases and
lessons learned from human feedback.

Retrieval is TF-IDF cosine similarity in pure Python: zero cost, no extra infrastructure,
and good enough for a corpus of this size. Results carry authority/status/date metadata so
the agent can resolve conflicting or outdated information explicitly (policy > human lesson >
doc > past case; superseded items are returned but flagged).
"""
import math
import re
from collections import Counter
from pathlib import Path

from resolver import config, db

STOP = set("""a an the and or of to in on for is are was were be been it this that with as at by from
not no yes we our you your they their i me my can could should would will shall do does did have has
had but if then so than too very just also into about over after before when what which who how why
there here all any some more most other such only own same up down out off again further once""".split())

AUTHORITY = {"policy": 4, "lesson": 3, "doc": 2, "prd": 2, "past_bug": 2, "case_resolution": 1}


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


def _tfidf_rank(query: str, docs: list[tuple[str, str]], k: int) -> list[tuple[str, float]]:
    """docs: [(id, text)] -> top-k [(id, score)]"""
    if not docs:
        return []
    tokenized = {doc_id: Counter(tokenize(text)) for doc_id, text in docs}
    n = len(docs)
    df = Counter()
    for counts in tokenized.values():
        df.update(counts.keys())
    idf = {t: math.log((n + 1) / (c + 1)) + 1 for t, c in df.items()}

    def vec(counts):
        return {t: (1 + math.log(c)) * idf.get(t, 1.0) for t, c in counts.items()}

    qv = vec(Counter(tokenize(query)))
    qn = math.sqrt(sum(v * v for v in qv.values())) or 1.0
    scored = []
    for doc_id, counts in tokenized.items():
        dv = vec(counts)
        dot = sum(qv[t] * dv[t] for t in qv if t in dv)
        if dot <= 0:
            continue
        dn = math.sqrt(sum(v * v for v in dv.values())) or 1.0
        scored.append((doc_id, dot / (qn * dn)))
    scored.sort(key=lambda x: -x[1])
    return scored[:k]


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
    db.execute("DELETE FROM knowledge WHERE source LIKE 'kb:%'")
    count = 0
    for path in sorted(kb_dir.rglob("*.md")):
        meta, body = _parse_front_matter(path.read_text(encoding="utf-8"))
        kind = meta.get("kind", "doc")
        title_match = re.search(r"^# (.+)$", body, re.M)
        title = meta.get("title") or (title_match.group(1).strip() if title_match else path.stem)
        db.insert("knowledge", {
            "id": meta.get("id", path.stem), "kind": kind, "title": title, "content": body.strip(),
            "source": f"kb:{path.relative_to(kb_dir).as_posix()}",
            "authority": int(meta.get("authority", AUTHORITY.get(kind, 2))),
            "status": meta.get("status", "active"), "superseded_by": meta.get("superseded_by"),
            "updated_at": meta.get("updated", db.now()[:10]),
        })
        count += 1
    return count


def add_item(item_id: str, kind: str, title: str, content: str, source: str) -> None:
    db.execute("INSERT OR REPLACE INTO knowledge (id, kind, title, content, source, authority, status, updated_at) "
               "VALUES (?,?,?,?,?,?, 'active', ?)",
               (item_id, kind, title, content, source, AUTHORITY.get(kind, 2), db.now()[:10]))


# ------------------------------------------------------------------ search

def search(query: str, kinds: list[str] | None = None, k: int = 5) -> list[dict]:
    if db.fault_enabled("kb_unavailable"):
        raise RuntimeError("knowledge store unavailable (injected fault)")
    rows = db.q("SELECT * FROM knowledge")
    if kinds:
        rows = [r for r in rows if r["kind"] in kinds]
    by_id = {r["id"]: r for r in rows}
    ranked = _tfidf_rank(query, [(r["id"], f"{r['title']} {r['title']} {r['content']}") for r in rows], k * 2)
    results = []
    for doc_id, score in ranked:
        r = by_id[doc_id]
        # small boost for authoritative, active knowledge; superseded items are demoted but still visible
        adj = score * (1 + 0.05 * r["authority"]) * (0.6 if r["status"] != "active" else 1.0)
        results.append({
            "id": r["id"], "kind": r["kind"], "title": r["title"], "status": r["status"],
            "superseded_by": r["superseded_by"], "authority": r["authority"], "updated": r["updated_at"],
            "source": r["source"], "score": round(adj, 3), "content": r["content"][:1500],
        })
    results.sort(key=lambda x: -x["score"])
    return results[:k]


def similar_cases(text: str, exclude_case_id: int | None = None, k: int = 4) -> list[dict]:
    cases = db.q("SELECT id, title, description, summary, status, classification, resolution FROM cases")
    docs = [(str(c["id"]), f"{c['title']} {c['description']} {c['summary']} {c['resolution']}")
            for c in cases if c["id"] != exclude_case_id]
    by_id = {str(c["id"]): c for c in cases}
    out = []
    for cid, score in _tfidf_rank(text, docs, k):
        if score < 0.12:
            continue
        c = by_id[cid]
        out.append({"case_id": c["id"], "title": c["title"], "status": c["status"],
                    "category": (c["classification"] or {}).get("category"), "score": round(score, 3),
                    "summary": (c["summary"] or c["description"])[:300], "resolution": c["resolution"][:300]})
    return out
