"""Server-Sent Events: push 'something changed' signals to the browser instead of having it poll.

The browser keeps one EventSource open. When a case, message, audit entry or notification changes, it receives a
small batch like {"events": [{"kind": "message", "case_id": 3}]} and re-fetches only the affected queries.
EventSource cannot send headers: an account is known by its session cookie, and a demo persona's id comes as a query
parameter and goes through the same check as the X-User-Id header.
"""
import asyncio
import json

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from resolver import auth, config, db
from resolver.events import bus

router = APIRouter(prefix="/api", tags=["realtime"])
HEARTBEAT_S = 15


def visible_events(user: dict, batch: list[dict]) -> list[dict]:
    """Drop events the user may not know about and collapse duplicates within the batch."""
    out, seen, cache = [], set(), {}
    for e in batch:
        key = (e["kind"], e["case_id"], e["recipient"])
        if key in seen:
            continue
        seen.add(key)
        if e["recipient"] and e["recipient"] not in (user["id"], f"role:{user['role']}"):
            continue
        # staff see every case, except on the public demo and except a persona (never a registered person's case)
        if e["case_id"] is not None and (config.settings.public_mode or not auth.staff(user) or auth.is_persona(user)):
            if e["case_id"] not in cache:
                case = db.get_case(e["case_id"])
                cache[e["case_id"]] = bool(case and auth.can_view_case(user, case))
            if not cache[e["case_id"]]:
                continue
        out.append({"kind": e["kind"], "case_id": e["case_id"]})
    return out


@router.get("/events")
async def stream(request: Request, user: str | None = Query(default=None, description="demo persona id (accounts use their session cookie)")):
    me = auth.user_for_stream(request, user)  # 401 before the stream opens
    sub = bus.subscribe(asyncio.get_running_loop())

    async def gen():
        try:
            yield "retry: 3000\nevent: ready\ndata: {}\n\n"
            while not await request.is_disconnected():
                try:
                    first = await asyncio.wait_for(sub.queue.get(), timeout=HEARTBEAT_S)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                await asyncio.sleep(0.15)  # let a burst of writes from one tool call arrive as one batch
                batch = [first]
                while not sub.queue.empty():
                    batch.append(sub.queue.get_nowait())
                if sub.overflowed:
                    sub.overflowed = False
                    yield "event: resync\ndata: {}\n\n"
                    continue
                events = visible_events(me, batch)
                if events:
                    yield f"event: change\ndata: {json.dumps({'events': events})}\n\n"
        finally:
            bus.unsubscribe(sub)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})
