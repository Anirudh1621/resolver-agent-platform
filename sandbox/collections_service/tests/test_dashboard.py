from collections_app.dashboard import collection_summary


def add_payments(conn, rows):
    conn.executemany("INSERT INTO payments VALUES (?,?,?,?,?,?)", rows)


def test_summary_counts_successful_payments(conn):
    add_payments(conn, [
        ("P1", "L-1", 1000, "2026-12-01T06:00:00Z", "SUCCESS", "UPI"),
        ("P2", "L-2", 500, "2026-12-01T09:30:00Z", "SUCCESS", "CASH"),
    ])
    s = collection_summary(conn, "2026-12-01")
    assert s["total_collected"] == 1500
    assert s["transactions"] == 2


def test_reversed_payments_excluded(conn):
    add_payments(conn, [
        ("P1", "L-1", 1000, "2026-12-01T06:00:00Z", "SUCCESS", "UPI"),
        ("P2", "L-1", 700, "2026-12-01T07:00:00Z", "REVERSED", "UPI"),
    ])
    assert collection_summary(conn, "2026-12-01")["total_collected"] == 1000


def test_by_channel_sums_to_total(conn):
    add_payments(conn, [
        ("P1", "L-1", 1000, "2026-12-01T06:00:00Z", "SUCCESS", "UPI"),
        ("P2", "L-2", 250, "2026-12-01T08:00:00Z", "SUCCESS", "NACH"),
        ("P3", "L-2", 300, "2026-12-01T10:00:00Z", "REVERSED", "NACH"),
        ("P4", "L-1", 400, "2026-12-01T11:00:00Z", "SUCCESS", "CASH"),
        ("P5", "L-2", 900, "2026-12-01T00:15:00Z", "BOUNCED", "NACH"),
        ("P6", "L-1", 350, "2026-11-30T20:00:00Z", "SUCCESS", "UPI"),
    ])
    s = collection_summary(conn, "2026-12-01")
    assert round(sum(s["by_channel"].values()), 2) == s["total_collected"]


def test_portfolio_filter(conn):
    add_payments(conn, [
        ("P1", "L-1", 1000, "2026-12-01T06:00:00Z", "SUCCESS", "UPI"),
        ("P2", "L-2", 500, "2026-12-01T06:30:00Z", "SUCCESS", "UPI"),
    ])
    assert collection_summary(conn, "2026-12-01", "BNPL")["total_collected"] == 500
