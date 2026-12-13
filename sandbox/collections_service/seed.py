"""Deterministically build the sandbox 'production' database and application log.

    python sandbox/collections_service/seed.py

Re-running produces identical data (fixed RNG seed).
"""
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from collections_app.dashboard import collection_summary  # noqa: E402
from collections_app.db import connect, init_schema  # noqa: E402
from collections_app.timeutil import IST  # noqa: E402

DB_PATH = ROOT / "data" / "collections.db"
LOG_PATH = ROOT / "logs" / "app.log"

rng = random.Random(42)
logs: list[tuple[str, str]] = []


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(dt: datetime, line: str) -> None:
    ts = utc_iso(dt)
    logs.append((ts, f"{ts} {line}"))


def daterange(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def ist(d: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm, ss), tzinfo=IST)


def main() -> None:
    DB_PATH.parent.mkdir(exist_ok=True)
    LOG_PATH.parent.mkdir(exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = connect(DB_PATH)
    init_schema(conn)

    # --- migrations ---------------------------------------------------------
    migrations = [
        ("0005", "add whatsapp_messages table", datetime(2026, 9, 1, 4, 0, tzinfo=timezone.utc)),
        ("0006", "add agent_sessions table", datetime(2026, 10, 14, 4, 0, tzinfo=timezone.utc)),
        ("0007", "add payment status BOUNCED for NACH returns (previously bounced mandates were not recorded at all)",
         datetime(2026, 11, 20, 4, 30, tzinfo=timezone.utc)),
    ]
    for v, desc, at in migrations:
        conn.execute("INSERT INTO schema_migrations VALUES (?,?,?)", (v, desc, utc_iso(at)))
        log(at, f"INFO  db.migration applied version={v} desc=\"{desc}\"")

    # --- borrowers & loans --------------------------------------------------
    states = ["MH", "KA", "DL", "UP", "TN", "WB", "GJ", "RJ"]
    first = ["Aarav", "Vivaan", "Ishaan", "Ananya", "Diya", "Kabir", "Meera", "Rohan", "Sara", "Tara", "Vikram", "Zoya"]
    last = ["Kumar", "Singh", "Iyer", "Das", "Gupta", "Reddy", "Joshi", "Khan", "Patil", "Bose"]
    borrowers = []
    for i in range(1, 151):
        b = (f"B-{i:04d}", f"{rng.choice(first)} {rng.choice(last)}", f"+91-9{rng.randint(100000000, 999999999)}",
             rng.choice(states), int(rng.random() < 0.05), int(rng.random() < 0.9))
        borrowers.append(b)
    conn.executemany("INSERT INTO borrowers VALUES (?,?,?,?,?,?)", borrowers)

    loans = []
    for i in range(1001, 1201):
        portfolio = rng.choices(["PL", "BNPL", "CC"], weights=[5, 3, 2])[0]
        loans.append((f"L-{i}", rng.choice(borrowers)[0], portfolio, float(rng.randint(20, 800) * 100), rng.randint(1, 180)))
    conn.executemany("INSERT INTO loans VALUES (?,?,?,?,?)", loans)
    loan_portfolio = {l[0]: l[2] for l in loans}

    # --- payments -----------------------------------------------------------
    payments = []
    pid = 1
    bounced_since = date(2026, 11, 20)
    for d in daterange(date(2026, 11, 15), date(2026, 12, 10)):
        for _ in range(rng.randint(35, 45)):
            loan = rng.choice(loans)[0]
            channel = rng.choices(["UPI", "NACH", "CASH", "PAYMENT_LINK"], weights=[45, 30, 10, 15])[0]
            if channel == "NACH" or rng.random() < 0.12:
                # NACH mandates and some UPI autopays settle in the early IST morning (before 05:30 IST = previous UTC day)
                local = ist(d, rng.randint(0, 5), rng.randint(0, 29), rng.randint(0, 59))
            else:
                local = ist(d, rng.randint(7, 22), rng.randint(0, 59), rng.randint(0, 59))
            amount = float(rng.randint(50, 1500) * 10)
            status = "SUCCESS"
            r = rng.random()
            if r < 0.03:
                status = "REVERSED"
            elif channel == "NACH" and r < 0.22:
                if d < bounced_since:
                    continue  # before migration 0007 bounced NACH presentations were not recorded
                status = "BOUNCED"
            payments.append((f"P-{pid:05d}", loan, amount, utc_iso(local), status, channel))
            pid += 1
    conn.executemany("INSERT INTO payments VALUES (?,?,?,?,?,?)", payments)

    # --- finance ledger (source of truth: SUCCESS only, IST business day) ----
    ledger: dict[tuple[str, str], list[float]] = {}
    for p in payments:
        if p[4] != "SUCCESS":
            continue
        bday = datetime.fromisoformat(p[3].replace("Z", "+00:00")).astimezone(IST).date().isoformat()
        key = (bday, loan_portfolio[p[1]])
        ledger.setdefault(key, [0.0, 0])
        ledger[key][0] += p[2]
        ledger[key][1] += 1
    conn.executemany("INSERT INTO finance_ledger VALUES (?,?,?,?)",
                     [(k[0], k[1], round(v[0], 2), v[1]) for k, v in sorted(ledger.items())])
    conn.commit()

    # reconciliation job logs (runs at 06:30 IST for the previous business day)
    for d in daterange(date(2026, 11, 15), date(2026, 12, 10)):
        dash = collection_summary(conn, d.isoformat())["total_collected"]
        led = sum(v[0] for k, v in ledger.items() if k[0] == d.isoformat())
        diff = dash - led
        pct = (diff / led * 100) if led else 0
        level = "WARN " if abs(pct) > 1 else "INFO "
        log(ist(d + timedelta(days=1), 6, 30),
            f"{level}reconciliation.dashboard_vs_ledger business_date={d} dashboard_total={dash:.2f} "
            f"ledger_total={led:.2f} diff={diff:+.2f} ({pct:+.1f}%)")

    # --- agents, call attempts, sessions --------------------------------------
    agents = [(f"AG-{i:02d}", f"Agent {i:02d}", ["early_bucket", "mid_bucket", "legal_recovery"][i % 3]) for i in range(1, 13)]
    conn.executemany("INSERT INTO agents VALUES (?,?,?)", agents)
    outcomes = ["NO_ANSWER", "BUSY", "SWITCHED_OFF", "WRONG_NUMBER", "CONNECTED", "PTP"]
    weights = [34, 8, 12, 6, 28, 12]
    attempts, sessions = [], []
    cid = 1
    for d in daterange(date(2026, 12, 1), date(2026, 12, 10)):
        for ag in agents:
            talk = wrap = 0
            for _ in range(rng.randint(50, 70)):
                local = ist(d, rng.randint(8, 18), rng.randint(0, 59), rng.randint(0, 59))
                outcome = rng.choices(outcomes, weights=weights)[0]
                ts = rng.randint(60, 300) if outcome == "CONNECTED" else rng.randint(120, 420) if outcome == "PTP" else rng.randint(0, 25)
                ws = rng.randint(70, 190) if outcome in ("CONNECTED", "PTP") else rng.randint(15, 40)
                talk += ts
                wrap += ws
                attempts.append((f"C-{cid:06d}", ag[0], rng.choice(loans)[0], utc_iso(local), outcome, ts, ws, None))
                cid += 1
            # agents trying to dial after the permitted window -> blocked
            for _ in range(rng.randint(0, 3)):
                local = ist(d, 19, rng.randint(0, 59), rng.randint(0, 59))
                loan = rng.choice(loans)[0]
                attempts.append((f"C-{cid:06d}", ag[0], loan, utc_iso(local), "BLOCKED", 0, 0, "OUTSIDE_PERMITTED_WINDOW"))
                cid += 1
                log(local, f"INFO  dialer.call_blocked agent={ag[0]} loan={loan} local_time={local.strftime('%H:%M')} IST "
                           f"reason=OUTSIDE_PERMITTED_WINDOW policy=COMP-7")
            talk_m, wrap_m = talk // 60, wrap // 60
            idle_m = rng.randint(70, 120)
            sessions.append((ag[0], d.isoformat(), 480, talk_m, wrap_m, idle_m))
    conn.executemany("INSERT INTO call_attempts VALUES (?,?,?,?,?,?,?,?)", attempts)
    conn.executemany("INSERT INTO agent_sessions VALUES (?,?,?,?,?,?)", sessions)

    # --- whatsapp -------------------------------------------------------------
    switch_at = datetime(2026, 12, 5, 6, 40, tzinfo=timezone.utc)
    log(switch_at, "INFO  config.changed key=whatsapp.template_name old=payment_reminder_v2 new=payment_reminder_v3 by=ops-config-bot")
    msgs = []
    mid = 1
    for d in daterange(date(2026, 12, 1), date(2026, 12, 10)):
        for _ in range(rng.randint(50, 65)):
            sent = ist(d, rng.randint(9, 18), rng.randint(0, 59))
            b = rng.choice(borrowers)
            if sent.astimezone(timezone.utc) >= switch_at:
                row = (f"W-{mid:05d}", b[0], "payment_reminder_v3", "FAILED", "132001",
                       "Template name does not exist in the translation", utc_iso(sent))
                if rng.random() < 0.15:
                    log(sent, f"ERROR whatsapp.send_failed borrower={b[0]} template=payment_reminder_v3 code=132001 "
                              f"msg=\"Template name does not exist in the translation\"")
            else:
                ok = rng.random() > 0.03
                row = (f"W-{mid:05d}", b[0], "payment_reminder_v2", rng.choice(["DELIVERED", "READ"]) if ok else "FAILED",
                       None if ok else "131026", None if ok else "Receiver is incapable of receiving this message", utc_iso(sent))
            msgs.append(row)
            mid += 1
    conn.executemany("INSERT INTO whatsapp_messages VALUES (?,?,?,?,?,?,?)", msgs)

    # --- misc noise -------------------------------------------------------------
    for d in daterange(date(2026, 12, 1), date(2026, 12, 10)):
        log(ist(d, 9, 0), "INFO  dashboard.cache_refresh ttl_seconds=900 status=ok")
        if rng.random() < 0.4:
            log(ist(d, rng.randint(10, 17), rng.randint(0, 59)),
                "WARN  reports.export_denied user=ops.riya role=ops_executive allowed=manager,admin")
        log(ist(d, 23, 59), "INFO  health.check status=ok p95_latency_ms=%d" % rng.randint(180, 420))

    conn.commit()
    conn.close()
    logs.sort(key=lambda x: x[0])
    LOG_PATH.write_text("\n".join(l for _, l in logs) + "\n", encoding="utf-8")
    print(f"seeded {DB_PATH} ({len(payments)} payments, {len(attempts)} call attempts, {len(msgs)} whatsapp msgs)")
    print(f"wrote {LOG_PATH} ({len(logs)} lines)")


if __name__ == "__main__":
    main()
