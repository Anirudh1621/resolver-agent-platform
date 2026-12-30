"""Request limits enforced on the server, whatever the client sends.

Public mode (PUBLIC_MODE=true, set in render.yaml for hosting): a demo over synthetic examples. Demo personas are
read-only there: every write in their name is refused (the X-User-Id header is only a persona switch, not a credential),
and so are the admin area, the audit log and the model endpoints for everyone. Registered accounts may sign up and sign
in, and save their own requests and messages; the agent never runs on them. Background workers, agent turns, model calls and
code execution are also switched off in the services themselves (config.Settings, orchestrator, sandbox), so a
route that slipped through here still could not start any of them.

Rate limits: write requests per user per minute (RATE_LIMIT_WRITES_PER_MINUTE), answered with 429 and Retry-After.
"""
import re
import threading
import time
from collections import defaultdict, deque

from fastapi import Request
from fastapi.responses import JSONResponse

from resolver import config

READ_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_BLOCKED_PREFIXES = ("/api/admin", "/api/audit")
PUBLIC_ALLOWED_ADMIN = ("/api/health",)
PUBLIC_ALLOWED_PREFIXES = ("/api/auth/",)   # sign-up, sign-in and the account itself (temporary on the demo)
PUBLIC_MESSAGE = ("This is a public demo with synthetic example data: demo personas cannot change anything, and the "
                  "agent is switched off. Create an account to save your own requests, or run Resolver locally (see the "
                  "README) to use the full workflow.")

_windows: dict[str, deque] = defaultdict(deque)
_lock = threading.Lock()


def _account_write(request: Request) -> bool:
    """On the public demo a registered person may save requests and messages on their own requests: nothing else, and
    without starting the agent (switched off in public mode). Demo personas stay read-only there."""
    path = request.url.path
    if request.method != "POST":
        return False
    if path not in ("/api/cases", "/api/cases/") and not _OWN_MESSAGE.fullmatch(path):
        return False
    from resolver import auth
    user = auth.session_from(request)
    return bool(user and user.get("kind") == "account")


_OWN_MESSAGE = re.compile(r"/api/cases/\d+/messages")


def public_mode_refusal(request: Request) -> JSONResponse | None:
    if not config.settings.public_mode:
        return None
    path = request.url.path
    if not path.startswith("/api/") or path in PUBLIC_ALLOWED_ADMIN:
        return None
    refused = JSONResponse({"detail": PUBLIC_MESSAGE, "public_mode": True}, status_code=403)
    if path.startswith(PUBLIC_BLOCKED_PREFIXES) or "/models" in path:
        return refused
    if request.method in READ_METHODS:
        return None
    if request.headers.get("x-user-id"):          # a demo persona: read-only on the public demo, whatever the route
        return refused
    if path.startswith(PUBLIC_ALLOWED_PREFIXES) or _account_write(request):
        return None
    return refused


def rate_limit_refusal(request: Request) -> JSONResponse | None:
    limit = config.settings.rate_limit_writes_per_minute
    if not limit or request.method in READ_METHODS or not request.url.path.startswith("/api/"):
        return None
    who = request.headers.get("x-user-id") or (request.client.host if request.client else "anonymous")
    now = time.monotonic()
    with _lock:
        window = _windows[who]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= limit:
            retry = max(1, int(60 - (now - window[0])) + 1)
            return JSONResponse({"detail": f"Too many changes in a minute (limit {limit}). Try again in {retry}s.",
                                 "retry_after_s": retry}, status_code=429, headers={"Retry-After": str(retry)})
        window.append(now)
    return None


def reset() -> None:
    with _lock:
        _windows.clear()
