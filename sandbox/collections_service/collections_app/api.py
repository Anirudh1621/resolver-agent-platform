"""HTTP API of the sample collections service."""
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException

from . import dashboard, dialer, reports
from .db import connect
from .settings import load_settings
from .timeutil import parse_utc


def create_app(db_path=None, settings_path=None) -> FastAPI:
    app = FastAPI(title="Collections Service (sandbox)")

    def conn():
        return connect(db_path, readonly=True)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/dashboard/summary")
    def summary(date: str, portfolio: str | None = None):
        with conn() as c:
            return dashboard.collection_summary(c, date, portfolio)

    @app.get("/dialer/can_call")
    def can_call(loan_id: str, at: str | None = None):
        settings = load_settings(settings_path)
        with conn() as c:
            row = c.execute(
                "SELECT b.* FROM loans l JOIN borrowers b ON b.id = l.borrower_id WHERE l.id = ?", (loan_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(404, "loan not found")
        now = parse_utc(at) if at else datetime.now(timezone.utc)
        allowed, reason = dialer.can_call(settings, now, dict(row))
        return {"loan_id": loan_id, "at_utc": now.isoformat(), "allowed": allowed, "reason": reason}

    @app.get("/reports/export")
    def export(start: str, end: str, role: str):
        settings = load_settings(settings_path)
        with conn() as c:
            try:
                csv_text = reports.export_collections_csv(c, settings, start, end, role)
            except PermissionError as e:
                raise HTTPException(403, str(e))
        return {"rows": csv_text.count("\n") - 1, "preview": csv_text[:500]}

    return app


app = create_app()
