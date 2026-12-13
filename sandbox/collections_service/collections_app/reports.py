"""Report exports."""
import csv
import io
import sqlite3


def export_collections_csv(conn: sqlite3.Connection, settings: dict, start: str, end: str, role: str) -> str:
    """Export payments between two UTC dates as CSV. Access is role-gated by configuration."""
    allowed = settings["reports"]["export_allowed_roles"]
    if role not in allowed:
        raise PermissionError(f"Role '{role}' cannot export reports (allowed: {', '.join(allowed)})")
    rows = conn.execute(
        """
        SELECT p.id, p.loan_id, l.portfolio, p.amount, p.status, p.channel, p.paid_at
        FROM payments p JOIN loans l ON l.id = p.loan_id
        WHERE date(p.paid_at) BETWEEN ? AND ? ORDER BY p.paid_at
        """,
        (start, end),
    ).fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["payment_id", "loan_id", "portfolio", "amount", "status", "channel", "paid_at"])
    for r in rows:
        writer.writerow(list(r))
    return buf.getvalue()
