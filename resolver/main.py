"""FastAPI application: REST API, Server-Sent Events and the web UI.

Run:  python -m uvicorn resolver.main:app --reload
"""
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from resolver import __version__, demo, web, workflow
from resolver.api import accounts_api, admin, cases, hitl, insights, knowledge_api, limits, stream

log = logging.getLogger("resolver.http")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    workflow.startup()
    admin.seed_faults()
    workflow.start_worker()
    demo.seed_in_background()
    yield


app = FastAPI(title="Resolver API", version=__version__, lifespan=lifespan,
              description="Autonomous AI product & engineering platform: cases, agent activity, human approvals, "
                          "knowledge and analytics. Sign in with an account (session cookie, POST /api/auth/login) or as a demo "
                          "persona by sending its id in the X-User-Id header.")


@app.middleware("http")
async def observe(request: Request, call_next):
    """Request id, timing, security headers and a structured log line per API call."""
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    started = time.perf_counter()
    try:
        response = limits.public_mode_refusal(request) or limits.rate_limit_refusal(request) or await call_next(request)
    except Exception:  # unexpected server error: log with traceback, answer without internals
        log.exception("unhandled error rid=%s %s %s", rid, request.method, request.url.path)
        response = JSONResponse({"detail": "internal server error", "request_id": rid}, status_code=500)
    ms = (time.perf_counter() - started) * 1000
    response.headers["X-Request-ID"] = rid
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    path = request.url.path
    if path.startswith("/api/") and path != "/api/events":
        log.info("rid=%s user=%s %s %s -> %s %.0fms", rid, request.headers.get("x-user-id", "-"), request.method,
                 path, response.status_code, ms)
    return response


for module in (accounts_api, admin, cases, hitl, insights, knowledge_api, stream):
    app.include_router(module.router)
web.mount(app)  # last: the UI's catch-all route must not shadow the API
