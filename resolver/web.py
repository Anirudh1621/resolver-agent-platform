"""Serves the built React UI (frontend/dist) with client-side routing fallback.

`/assets/*` are content-hashed files (cached for a year); every other non-API GET returns index.html so deep links
such as /cases/3 work. If the UI has not been built, a short page explains how to build it; the API still works.
"""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from resolver import config

NOT_BUILT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Resolver</title>
<style>body{font:15px/1.6 system-ui,sans-serif;max-width:640px;margin:12vh auto;padding:0 20px;color:#18181b}
code{background:#f4f4f5;padding:2px 6px;border-radius:4px}</style></head><body>
<h1>Resolver API is running</h1><p>The web UI has not been built yet. Build it once:</p>
<p><code>cd frontend &amp;&amp; npm ci &amp;&amp; npm run build</code></p>
<p>Then reload this page. The REST API is documented at <a href="/docs">/docs</a>.</p></body></html>"""


class _CachedStatic(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


def mount(app: FastAPI) -> None:
    dist: Path = config.settings.web_dist
    if (dist / "assets").is_dir():
        app.mount("/assets", _CachedStatic(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/") or path in ("docs", "redoc", "openapi.json"):
            raise HTTPException(404, "not found")
        root = config.settings.web_dist
        candidate = (root / path).resolve()
        if path and candidate.is_file() and root.resolve() in candidate.parents:
            return FileResponse(candidate)  # favicon, logo, manifest
        index = root / "index.html"
        if index.exists():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(NOT_BUILT)
