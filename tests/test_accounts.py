"""Registered accounts: sign-up, sign-in, sessions, password reset, administration, and how they live next to the demo
personas, locally and on the public demo."""
import logging
import re

import pytest
from fastapi.testclient import TestClient

from resolver import accounts, config, db, workflow
from resolver.main import app

APP = {"X-Resolver-Client": "web"}
PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def fresh_throttle():
    accounts.reset_throttle()
    yield
    accounts.reset_throttle()


def register(c, email="asha@example.com", name="Asha Iyer", password=PASSWORD, **extra):
    return c.post("/api/auth/register", json={"name": name, "email": email, "password": password, **extra}, headers=APP)


def login(c, email="asha@example.com", password=PASSWORD):
    return c.post("/api/auth/login", json={"email": email, "password": password}, headers=APP)


def new_request(c, text="The collections dashboard total looks wrong for yesterday."):
    return c.post("/api/cases", json={"text": text}, headers=APP)


@pytest.fixture
def public(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    config.reload_settings()
    workflow.startup()
    yield
    monkeypatch.setenv("PUBLIC_MODE", "false")
    config.reload_settings()


# ------------------------------------------------------------------ sign-up and sign-in

def test_a_new_account_is_a_signed_in_requester_and_no_secret_leaves_the_server():
    with TestClient(app) as c:
        r = register(c, title="Collections analyst", department="Collections")
        assert r.status_code == 200 and accounts.COOKIE in r.cookies
        me = c.get("/api/me").json()
        assert (me["role"], me["kind"], me["email"], me["department"]) == ("requester", "account", "asha@example.com", "Collections")
        assert "case.view_all" not in me["permissions"]
        stored = db.q1("SELECT password_hash FROM accounts WHERE user_id=?", (me["id"],))["password_hash"]
        assert stored.startswith("scrypt$") and PASSWORD not in stored
        assert db.q1("SELECT * FROM sessions")["token_hash"] != r.cookies[accounts.COOKIE]          # only a hash is kept
        for path in ("/api/me", "/api/users", f"/api/cases/{new_request(c).json()['id']}"):
            body = c.get(path).text
            assert "password" not in body and "scrypt" not in body and r.cookies[accounts.COOKIE] not in body, path
        assert "asha@example.com" not in c.get("/api/users").text                                   # emails stay private


@pytest.mark.parametrize("payload, status", [
    ({"name": "A", "email": "not-an-email", "password": PASSWORD}, 400),
    ({"name": "A", "email": "a@example.com", "password": "short"}, 400),
    ({"name": "A", "email": "a@example.com", "password": "1234567890123"}, 400),       # digits only
    ({"name": "  ", "email": "a@example.com", "password": PASSWORD}, 400),
])
def test_registration_refuses_unusable_details(payload, status):
    with TestClient(app) as c:
        assert c.post("/api/auth/register", json=payload, headers=APP).status_code == status
        assert not db.q1("SELECT 1 FROM accounts")


def test_an_email_is_registered_once_whatever_its_case():
    with TestClient(app) as c:
        assert register(c).status_code == 200
        assert register(c, email="ASHA@Example.com").status_code == 409


def test_sign_in_gives_one_answer_for_every_failure_and_pauses_after_repeated_failures():
    with TestClient(app) as c:
        register(c)
        c.post("/api/auth/logout", headers=APP)
        wrong, unknown = login(c, password="not the password"), login(c, email="nobody@example.com")
        assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()
        assert login(c).status_code == 200 and c.get("/api/me").json()["email"] == "asha@example.com"
        c.post("/api/auth/logout", headers=APP)
        for _ in range(accounts.FAILS):
            login(c, password="still not it")
        assert login(c).status_code == 429                                  # even the right password waits now


def test_failures_for_one_email_do_not_lock_out_other_people_behind_the_same_address():
    with TestClient(app) as c:
        register(c)
        register(c, email="ben@example.com", name="Ben Roy")
        c.post("/api/auth/logout", headers=APP)
        for _ in range(accounts.FAILS):
            login(c, password="guessing")                                   # someone guesses Asha's password
        assert login(c, email="ben@example.com").status_code == 200        # same address, other person: fine
        c.post("/api/auth/logout", headers=APP)
        for i in range(accounts.ADDRESS_FAILS):
            login(c, email=f"guess{i}@example.com")                         # many emails from one address
        assert login(c, email="ben@example.com").status_code == 429


def test_signing_out_ends_the_session_on_the_server():
    with TestClient(app) as c:
        token = register(c).cookies[accounts.COOKIE]
        assert c.post("/api/auth/logout", headers=APP).status_code == 200
        assert c.get("/api/me").status_code == 401
        c.cookies.set(accounts.COOKIE, token)                               # a copied cookie is no use afterwards
        assert c.get("/api/me").status_code == 401


def test_an_expired_session_is_refused():
    with TestClient(app) as c:
        register(c)
        db.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00Z'")
        assert c.get("/api/me").status_code == 401


# ------------------------------------------------------------------ the session cookie is not a way in for other sites

def test_a_change_made_with_the_cookie_needs_the_apps_own_header():
    with TestClient(app) as c:
        register(c)
        assert c.post("/api/cases", json={"text": "Please check the export."}).status_code == 403
        assert new_request(c).status_code == 200
        assert c.get("/api/cases").status_code == 200                       # reading needs no header
        assert c.post("/api/auth/logout").status_code == 403
        assert c.post("/api/auth/register", json={"name": "B", "email": "b@example.com", "password": PASSWORD}).status_code == 403


def test_the_persona_header_cannot_sign_in_as_an_account():
    with TestClient(app) as c:
        uid = register(c).json()["id"]
        c.cookies.clear()
        assert c.get("/api/me", headers={"X-User-Id": uid}).status_code == 401
        assert c.get(f"/api/events?user={uid}").status_code == 401


def test_demo_personas_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("DEMO_PERSONAS", "false")
    config.reload_settings()
    with TestClient(app) as c:
        assert c.get("/api/me", headers={"X-User-Id": "priya"}).status_code == 401
        assert c.get("/api/auth/config").json()["demo_personas"] is False
        register(c)
        assert c.get("/api/me").status_code == 200


def test_registration_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("ALLOW_REGISTRATION", "false")
    config.reload_settings()
    with TestClient(app) as c:
        assert register(c).status_code == 403


# ------------------------------------------------------------------ people see their own requests

def test_registered_requesters_see_only_their_own_requests():
    with TestClient(app) as asha, TestClient(app) as ben:
        register(asha)
        register(ben, email="ben@example.com", name="Ben Roy")
        cid = new_request(asha).json()["id"]
        assert asha.get(f"/api/cases/{cid}").status_code == 200
        assert ben.get(f"/api/cases/{cid}").status_code == 403
        assert [x["id"] for x in ben.get("/api/cases").json()] == []
        assert ben.post(f"/api/cases/{cid}/messages", json={"text": "me too"}, headers=APP).status_code == 403


# ------------------------------------------------------------------ profile and password

def test_the_profile_and_password_belong_to_the_account():
    with TestClient(app) as c, TestClient(app) as other:
        register(c)
        login(other)                                                         # a second browser
        r = c.post("/api/auth/profile", json={"name": "Asha I.", "title": "Analyst", "department": "Risk"}, headers=APP)
        assert r.status_code == 200 and c.get("/api/me").json()["department"] == "Risk"
        assert c.post("/api/auth/password", json={"current": "wrong", "new": "a brand new secret"}, headers=APP).status_code == 400
        assert c.post("/api/auth/password", json={"current": PASSWORD, "new": "a brand new secret"}, headers=APP).status_code == 200
        assert c.get("/api/me").status_code == 200                           # this browser stays signed in
        assert other.get("/api/me").status_code == 401                       # the other one is signed out
        assert login(other).status_code == 401 and login(other, password="a brand new secret").status_code == 200
        demo = c.post("/api/auth/profile", json={"name": "X"}, headers={**APP, "X-User-Id": "riya"})
        assert demo.status_code == 400                                       # a persona has no account to change


@pytest.fixture
def reset_links(monkeypatch):
    monkeypatch.setenv("PASSWORD_RESET_LOG_LINKS", "true")       # local development only
    config.reload_settings()


def test_without_an_email_service_password_recovery_is_off_and_says_so(caplog):
    with TestClient(app) as c:
        register(c)
        cfg = c.get("/api/auth/config").json()
        assert cfg["password_reset"] is False and "cannot send email" in cfg["password_reset_note"]
        with caplog.at_level(logging.DEBUG):
            r = c.post("/api/auth/forgot", json={"email": "asha@example.com"}, headers=APP)
        assert r.status_code == 403 and "cannot send email" in r.json()["detail"]
        assert "reset=" not in caplog.text and not db.q1("SELECT 1 FROM password_resets")
        assert c.post("/api/auth/reset", json={"token": "x" * 40, "new": "whatever it is"}, headers=APP).status_code == 403


def test_the_public_demo_never_logs_a_reset_link_even_when_asked_to(monkeypatch, caplog):
    monkeypatch.setenv("PASSWORD_RESET_LOG_LINKS", "true")
    monkeypatch.setenv("PUBLIC_MODE", "true")
    config.reload_settings()
    workflow.startup()
    try:
        with TestClient(app) as c:
            register(c)
            assert c.get("/api/auth/config").json()["password_reset"] is False
            with caplog.at_level(logging.DEBUG):
                assert c.post("/api/auth/forgot", json={"email": "asha@example.com"}, headers=APP).status_code == 403
            assert "reset=" not in caplog.text and not db.q1("SELECT 1 FROM password_resets")
    finally:
        monkeypatch.setenv("PUBLIC_MODE", "false")
        config.reload_settings()


def test_a_reset_link_works_once_and_signs_out_everywhere(reset_links, caplog):
    with TestClient(app) as c:
        register(c)
        with caplog.at_level(logging.WARNING, logger="resolver.accounts"):
            same = [c.post("/api/auth/forgot", json={"email": e}, headers=APP).json() for e in ("asha@example.com", "nobody@example.com")]
        assert same[0] == same[1]                                            # does not tell whether the email exists
        token = re.search(r"\?reset=(\S+)", caplog.text).group(1)
        assert "asha@example.com" not in caplog.text
        assert c.post("/api/auth/reset", json={"token": token, "new": "reset to this one"}, headers=APP).status_code == 200
        assert c.get("/api/me").status_code == 401
        assert c.post("/api/auth/reset", json={"token": token, "new": "and again this"}, headers=APP).status_code == 400
        assert login(c).status_code == 401 and login(c, password="reset to this one").status_code == 200


# ------------------------------------------------------------------ administration

def test_only_an_administrator_assigns_roles_and_the_first_one_is_made_on_the_server():
    with TestClient(app) as boss, TestClient(app) as asha:
        register(boss, email="boss@example.com", name="Mira Shah")
        uid = register(asha).json()["id"]
        assert boss.get("/api/admin/accounts").status_code == 403            # a new account is a requester
        assert asha.post(f"/api/admin/accounts/{uid}", json={"role": "admin"}, headers=APP).status_code == 403
        boss_id = accounts.make_admin("boss@example.com")
        listed = boss.get("/api/admin/accounts").json()
        assert {a["email"] for a in listed} == {"boss@example.com", "asha@example.com"} and "password_hash" not in listed[0]
        assert boss.post(f"/api/admin/accounts/{uid}", json={"role": "wizard"}, headers=APP).status_code == 400
        assert boss.post(f"/api/admin/accounts/{boss_id}", json={"role": "requester"}, headers=APP).status_code == 400
        assert boss.post("/api/admin/accounts/priya", json={"role": "admin"}, headers=APP).status_code == 404   # personas are not accounts
        r = boss.post(f"/api/admin/accounts/{uid}", json={"role": "engineer", "department": "Platform"}, headers=APP)
        assert r.status_code == 200 and r.json()["role"] == "engineer"
        assert "case.view_all" in asha.get("/api/me").json()["permissions"]
        assert db.q1("SELECT 1 FROM audit_log WHERE action='account.updated'")


def test_a_disabled_account_is_signed_out_and_cannot_sign_in():
    with TestClient(app) as boss, TestClient(app) as asha:
        register(boss, email="boss@example.com")
        uid = register(asha).json()["id"]
        accounts.make_admin("boss@example.com")
        assert boss.post(f"/api/admin/accounts/{uid}", json={"disabled": True}, headers=APP).status_code == 200
        assert asha.get("/api/me").status_code == 401 and login(asha).status_code == 401


# ------------------------------------------------------------------ the public demo

def test_on_the_public_demo_accounts_are_private_and_the_agent_stays_off(public, new_case):
    example, _ = new_case()
    db.update_case(example, is_example=1)
    with TestClient(app) as asha, TestClient(app) as ben:
        register(asha)
        register(ben, email="ben@example.com", name="Ben Roy")
        r = new_request(asha)
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        assert asha.post(f"/api/cases/{cid}/messages", json={"text": "It started on Monday."}, headers=APP).status_code == 200
        assert not db.get_case(cid)["busy"] and not db.q1("SELECT 1 FROM audit_log WHERE action LIKE 'turn.%' AND case_id=?", (cid,))
        assert {x["id"] for x in asha.get("/api/cases").json()} == {example, cid}
        assert {x["id"] for x in ben.get("/api/cases").json()} == {example}
        assert ben.post(f"/api/cases/{cid}/messages", json={"text": "hi"}, headers=APP).status_code == 403
        # anyone may pick the admin persona there: it still sees only the examples and changes nothing
        assert asha.get(f"/api/cases/{cid}", headers={"X-User-Id": "admin"}).status_code == 403
        assert asha.post("/api/cases", json={"text": "x"}, headers={**APP, "X-User-Id": "riya"}).status_code == 403
        assert asha.get("/api/admin/accounts").status_code == 403
        assert "Ben Roy" not in asha.get("/api/users").text                 # nobody sees who else registered
        assert asha.post(f"/api/cases/{cid}/retry", headers=APP).status_code == 403       # only requests and messages


# ------------------------------------------------------------------ demo personas never reach registered people (locally too)

def _account_case(c) -> int:
    """A registered requester's case, with records of every kind attached to it."""
    cid = new_request(c, "Payment reminders for the Pune branch go out twice.").json()["id"]
    db.insert("approvals", {"case_id": cid, "kind": "config_change", "requested_role": "engineer", "summary": "Pune reminder change",
                            "created_at": db.now()})
    tid = db.insert("tickets", {"case_id": cid, "kind": "engineering", "assignee_role": "engineer", "title": "Pune reminders", "description": "x",
                                "created_at": db.now(), "updated_at": db.now()})
    did = db.insert("decisions", {"case_id": cid, "topic": "scope", "statement": "Pune only", "status": "proposed",
                                  "created_at": db.now(), "updated_at": db.now()})
    db.insert("conflicts", {"case_id": cid, "decision_id": did, "existing_statement": "a", "proposed_statement": "b",
                            "rationale": "c", "created_at": db.now()})
    db.notify("role:engineer", "New Pune reminder change on a registered person's case", cid)
    db.insert("knowledge", {"id": "res-pune", "kind": "case_resolution", "title": "Pune reminders resolved",
                            "content": "Pune duplicate reminder fix", "source": f"case:{cid}", "updated_at": db.now()})
    return cid, tid, did


PERSONAS = ["riya", "arjun", "neha", "priya", "dev", "kavita", "admin"]


def test_no_demo_persona_can_reach_a_registered_persons_case_or_details():
    with TestClient(app) as asha, TestClient(app) as demo:
        uid = register(asha, title="Branch lead", department="Pune collections").json()["id"]
        cid, tid, did = _account_case(asha)
        for p in PERSONAS:
            h = {"X-User-Id": p, **APP}
            assert demo.get(f"/api/cases/{cid}", headers=h).status_code == 403, p
            assert cid not in [x["id"] for x in demo.get("/api/cases", headers=h).json()], p
            for path in ("/api/approvals", "/api/approvals/history", "/api/conflicts", "/api/tickets", "/api/notifications",
                         "/api/overview", "/api/metrics", "/api/analytics", "/api/users", "/api/knowledge?q=Pune", "/api/knowledge"):
                body = demo.get(path, headers=h).text
                assert "Pune" not in body and uid not in body and "asha" not in body.lower(), (p, path)
            assert demo.get("/api/knowledge/res-pune", headers=h).status_code == 404, p
            assert demo.post(f"/api/cases/{cid}/messages", json={"text": "hi"}, headers=h).status_code == 403, p
            assert demo.post(f"/api/cases/{cid}/close", json={"text": ""}, headers=h).status_code in (403, 404), p
            assert demo.post(f"/api/cases/{cid}/participants", json={"text": p}, headers=h).status_code in (403, 404), p
            assert demo.post("/api/approvals/1/decide", json={"decision": "approved"}, headers=h).status_code == 404, p
            assert demo.patch(f"/api/tickets/{tid}", json={"status": "done"}, headers=h).status_code == 404, p
            assert demo.post("/api/conflicts/1/resolve", json={"outcome": "keep_existing"}, headers=h).status_code == 404, p
            assert demo.post(f"/api/decisions/{did}/confirm", json={"accept": True}, headers=h).status_code == 404, p
        # the demo administrator: no account list, no account change, no trace of registered people in the audit log
        h = {"X-User-Id": "admin", **APP}
        assert demo.get("/api/admin/accounts", headers=h).status_code == 403
        assert demo.post(f"/api/admin/accounts/{uid}", json={"role": "admin"}, headers=h).status_code == 403
        audit = demo.get("/api/audit", headers=h).text
        assert "Pune" not in audit and uid not in audit and "account." not in audit
        assert db.get_case(cid)["status"] != "closed" and auth_role(uid) == "requester"
        # the person themself still has everything
        assert asha.get(f"/api/cases/{cid}").status_code == 200
        assert any(t["id"] == tid for t in asha.get("/api/tickets").json())


def auth_role(uid):
    return db.q1("SELECT role FROM users WHERE id=?", (uid,))["role"]


def test_a_registered_administrator_manages_accounts_and_sees_their_cases():
    with TestClient(app) as boss, TestClient(app) as asha:
        register(boss, email="boss@example.com", name="Mira Shah")
        register(asha)
        cid, _, _ = _account_case(asha)
        accounts.make_admin("boss@example.com")
        assert boss.get("/api/admin/accounts").status_code == 200
        assert boss.get(f"/api/cases/{cid}").status_code == 200
        assert "Asha Iyer" in boss.get("/api/users").text                 # registered people see each other's names, never emails
        assert "asha@example.com" not in boss.get("/api/users").text


def test_the_agent_on_a_demo_case_never_learns_about_registered_people(new_case):
    from resolver import access
    from resolver.agent.context import render_case_file
    with TestClient(app) as asha:
        register(asha)
        private, _, _ = _account_case(asha)
    demo_case, _ = new_case()
    text = render_case_file(demo_case)
    assert "Asha" not in text and "Pune" not in text
    assert "Asha" in render_case_file(private)                              # on her own case the agent knows who she is
    assert not access.case_filter_for_case(demo_case)(db.get_case(private))
    assert not access.knowledge_filter_for_case(demo_case)(db.q1("SELECT * FROM knowledge WHERE id='res-pune'"))


# ------------------------------------------------------------------ installation-wide controls

ADMIN = {"X-User-Id": "admin"}
PLATFORM_WRITES = [("post", "/api/admin/faults", {"name": "llm_down", "enabled": True}),
                   ("post", "/api/admin/model", {"model": "another-model"}),
                   ("post", "/api/admin/run-followups", None),
                   ("post", "/api/admin/reset-sandbox", None)]


def _fault_on(name="llm_down"):
    return bool((db.q1("SELECT enabled FROM faults WHERE name=?", (name,)) or {"enabled": 0})["enabled"])


def test_without_registered_accounts_the_demo_administrator_keeps_every_demo_control():
    with TestClient(app) as c:
        assert c.get("/api/me", headers=ADMIN).json()["locked_permissions"] == []
        assert c.get("/api/admin/faults", headers=ADMIN).status_code == 200
        assert c.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers=ADMIN).status_code == 200
        assert c.post("/api/admin/faults", json={"name": "llm_down", "enabled": False}, headers=ADMIN).status_code == 200
        assert c.post("/api/admin/run-followups", headers=ADMIN).status_code == 200


def test_once_accounts_exist_the_demo_administrator_cannot_change_the_installation_even_by_direct_request():
    with TestClient(app) as asha, TestClient(app) as guest:
        register(asha)
        assert set(guest.get("/api/me", headers=ADMIN).json()["locked_permissions"]) == {
            "faults.manage", "followups.run", "sandbox.reset", "settings.manage"}
        model = config.settings.llm_model
        for method, path, body in PLATFORM_WRITES:
            r = getattr(guest, method)(path, json=body, headers=ADMIN) if body else getattr(guest, method)(path, headers=ADMIN)
            assert r.status_code == 403 and "registered administrator" in r.json()["detail"], path
        for path in ("/api/admin/faults", "/api/admin/models"):
            assert guest.get(path, headers=ADMIN).status_code == 403, path
        assert not _fault_on() and config.settings.llm_model == model
        denied = db.q("SELECT details FROM audit_log WHERE action='rbac.denied' AND actor_id='admin'")
        assert len(denied) >= len(PLATFORM_WRITES) and all(d["details"]["persona_locked"] for d in denied)
        # the rest of the demo administrator's role is unchanged, and other personas get the usual answer
        assert guest.get("/api/admin/system", headers=ADMIN).status_code == 200
        r = guest.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers={"X-User-Id": "priya"})
        assert r.status_code == 403 and "lacks permission" in r.json()["detail"]


def test_a_registered_administrator_keeps_the_installation_wide_controls():
    with TestClient(app) as boss:
        register(boss, email="boss@example.com", name="Mira Shah")
        accounts.make_admin("boss@example.com")
        assert boss.get("/api/me").json()["locked_permissions"] == []
        assert boss.get("/api/admin/faults").status_code == 200
        assert boss.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers=APP).status_code == 200
        assert _fault_on()
        assert boss.post("/api/admin/faults", json={"name": "llm_down", "enabled": False}, headers=APP).status_code == 200
        assert boss.post("/api/admin/run-followups", headers=APP).status_code == 200
        assert boss.post("/api/admin/reset-sandbox", headers=APP).status_code == 200
