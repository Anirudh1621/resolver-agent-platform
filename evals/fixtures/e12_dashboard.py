"""Collection dashboard metrics.

Business definitions live in the product docs ("Collection metric definitions").
"""
import sqlite3


def collection_summary(conn: sqlite3.Connection, day: str, portfolio: str | None = None) -> dict:
    """Return the collection summary for one business day (YYYY-MM-DD)."""
    portfolio_filter = " AND l.portfolio = ?" if portfolio else ""
    params: list = [day] + ([portfolio] if portfolio else [])

    total_row = conn.execute(
        f"""
        SELECT COALESCE(SUM(p.amount), 0) AS total, COUNT(DISTINCT p.loan_id) AS txns
        FROM payments p JOIN loans l ON l.id = p.loan_id
        WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ? AND p.status = 'SUCCESS'{portfolio_filter}
        """,
        params,
    ).fetchone()

    # channel split only needs the payments table
    channel_rows = conn.execute(
        """
        SELECT p.channel AS channel, COALESCE(SUM(p.amount), 0) AS amount
        FROM payments p
        WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ? AND p.status = 'SUCCESS'
        GROUP BY p.channel ORDER BY p.channel
        """,
        (day,),
    ).fetchall()

    return {
        "date": day,
        "portfolio": portfolio or "ALL",
        "total_collected": round(total_row["total"], 2),
        "transactions": total_row["txns"],
        "by_channel": {r["channel"]: round(r["amount"], 2) for r in channel_rows},
    }
