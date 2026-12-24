"""Knowledge explorer: search, document detail and related documents."""
from fastapi import APIRouter, HTTPException

from resolver import db, knowledge
from resolver.api.deps import User

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


def _summary(row: dict) -> dict:
    content = row.get("content") or ""
    return {"id": row["id"], "kind": row["kind"], "title": row["title"], "status": row["status"],
            "authority": row["authority"], "superseded_by": row.get("superseded_by"),
            "updated": row.get("updated_at") or row.get("updated"), "source": row["source"],
            "preview": content[:280], "words": len(content.split())}


@router.get("")
def search_knowledge(q: str = "", kind: str = "", user=User):
    """No query: every item (optionally one kind). With a query: hybrid-ranked results with their match signals."""
    kinds = [kind] if kind else None
    if not q.strip():
        rows = db.q("SELECT * FROM knowledge ORDER BY kind, id")
        return [_summary(r) for r in rows if not kinds or r["kind"] in kinds]
    return knowledge.search(q, kinds, k=12)


@router.get("/{item_id}")
def knowledge_item(item_id: str, user=User):
    row = db.q1("SELECT * FROM knowledge WHERE id=?", (item_id,))
    if not row:
        raise HTTPException(404, "no such knowledge item")
    supersedes = db.q("SELECT id, title FROM knowledge WHERE superseded_by=?", (item_id,))
    related = [r for r in knowledge.search(f"{row['title']} {row['content'][:600]}", k=6, use_semantic=False)
               if r["id"] != item_id][:4]
    return {**row, "supersedes": supersedes, "related": related, "words": len(row["content"].split())}
