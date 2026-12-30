"""Registered accounts: sign-up, sign-in, sessions, password reset and administration of people.

Two kinds of people use Resolver:
  - demo personas (users.kind = 'demo'): seeded, picked from the sign-in screen without a password, sent as X-User-Id;
  - accounts (users.kind = 'account'): registered with an email and a password, signed in with a session cookie.

A new account is a requester. Only an administrator gives anyone another role (`set_role`); the first administrator
is made on the server itself (`python -m resolver.cli make-admin <email>`), never through the web.

Secrets: passwords are hashed with scrypt (salt and parameters stored with the hash); session and reset tokens are
random and only their SHA-256 is stored, so a copy of the database does not let anyone sign in.
"""
import base64
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from resolver import auth, config, db

log = logging.getLogger("resolver.accounts")

COOKIE = "resolver_session"
CLIENT_HEADER = "x-resolver-client"   # sent by the web app; a cross-site form or image cannot send it (CSRF guard)
PASSWORD_MIN, PASSWORD_MAX = 10, 128
RESET_MINUTES = 60
PUBLIC_ACCOUNT_LIMIT = 500   # the public demo keeps its accounts only until the next restart; this bounds the space they take
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}

# Failed sign-ins within WINDOW seconds: FAILS per email, then a pause for that email. Per network address the limit is much
# higher: behind a hosting proxy many visitors share one address, and one of them must not lock everyone else out.
FAILS, ADDRESS_FAILS, WINDOW = 5, 50, 15 * 60
_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()


# ---------------------------------------------------------------- passwords and tokens

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **_SCRYPT)
    enc = lambda b: base64.b64encode(b).decode()
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${enc(salt)}${enc(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(expected), maxmem=64 * 1024 * 1024)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _at(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_password(password: str) -> None:
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise HTTPException(400, f"The password must have {PASSWORD_MIN} to {PASSWORD_MAX} characters.")
    if password.isdigit() or len(set(password)) < 4:
        raise HTTPException(400, "Choose a less predictable password.")


def normal_email(email: str) -> str:
    email = (email or "").strip().lower()
    if len(email) > 254 or not _EMAIL.match(email):
        raise HTTPException(400, "Enter a valid email address.")
    return email


def _clean(text: str, field: str, limit: int = 80, required: bool = False) -> str:
    text = " ".join((text or "").split())
    if required and not text:
        raise HTTPException(400, f"Enter your {field}.")
    if len(text) > limit:
        raise HTTPException(400, f"The {field} can have at most {limit} characters.")
    return text


# ---------------------------------------------------------------- sign-up and sign-in

def register(name: str, email: str, password: str, title: str = "", department: str = "") -> dict:
    if not config.settings.allow_registration:
        raise HTTPException(403, "Registration is switched off on this installation.")
    name, email = _clean(name, "name", required=True), normal_email(email)
    title, department = _clean(title, "job title"), _clean(department, "department")
    _check_password(password)
    hashed = hash_password(password)
    uid = f"u-{secrets.token_hex(6)}"
    if config.settings.public_mode and db.q1("SELECT COUNT(*) AS n FROM accounts")["n"] >= PUBLIC_ACCOUNT_LIMIT:
        raise HTTPException(503, "The public demo has reached its number of accounts. Run Resolver locally instead.")
    with db.tx():
        if db.q1("SELECT 1 FROM accounts WHERE email=?", (email,)):
            raise HTTPException(409, "An account with this email already exists. Sign in instead.")
        db.execute("INSERT INTO users (id, name, role, title, kind, department) VALUES (?,?,?,?,?,?)",
                   (uid, name, "requester", title or "Requester", "account", department))
        db.execute("INSERT INTO accounts (user_id, email, password_hash, created_at) VALUES (?,?,?,?)",
                   (uid, email, hashed, db.now()))
    db.audit("account.registered", {"user": uid}, actor_type="user", actor_id=uid)
    return auth.get_user(uid)


def _throttled(keys: list[str]) -> bool:
    now = time.monotonic()
    with _fails_lock:
        for k in keys:
            _fails[k] = [t for t in _fails.get(k, []) if now - t < WINDOW]
        return any(len(_fails[k]) >= (ADDRESS_FAILS if k.startswith("addr:") else FAILS) for k in keys)


def _failed(keys: list[str]) -> None:
    with _fails_lock:
        for k in keys:
            _fails.setdefault(k, []).append(time.monotonic())


def reset_throttle() -> None:
    with _fails_lock:
        _fails.clear()


def authenticate(email: str, password: str, address: str = "") -> dict:
    """The account for these credentials; one error for every failure, so it does not tell which part was wrong."""
    email = (email or "").strip().lower()
    keys = [f"email:{email}", f"addr:{address}"]
    if _throttled(keys):
        raise HTTPException(429, "Too many failed sign-ins. Wait 15 minutes and try again.")
    row = db.q1("SELECT * FROM accounts WHERE email=?", (email,)) if len(password or "") <= PASSWORD_MAX else None
    ok = verify_password(password or "", row["password_hash"]) if row else verify_password(password or "", _DUMMY)
    if not row or not ok or row["disabled"]:
        _failed(keys)
        db.audit("account.sign_in_failed", {"known": bool(row)}, actor_type="user", actor_id=row["user_id"] if row else None, ok=False)
        raise HTTPException(401, "The email or password is not correct.")
    return auth.get_user(row["user_id"])


_DUMMY = hash_password(secrets.token_hex(8))   # unknown emails take as long as known ones


# ---------------------------------------------------------------- sessions

def start_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
               (_digest(token), user_id, db.now(), _at(timedelta(days=config.settings.session_days))))
    db.execute("DELETE FROM sessions WHERE expires_at < ?", (db.now(),))
    db.audit("account.signed_in", {}, actor_type="user", actor_id=user_id)
    return token


def session_user(token: str | None) -> dict | None:
    """The signed-in account for a session cookie, or None (unknown, expired or disabled)."""
    if not token or len(token) > 200:
        return None
    row = db.q1("SELECT s.user_id, s.expires_at, a.disabled FROM sessions s JOIN accounts a ON a.user_id = s.user_id "
                "WHERE s.token_hash=?", (_digest(token),))
    if not row or row["disabled"] or row["expires_at"] < db.now():
        return None
    renew = _at(timedelta(days=config.settings.session_days))
    if row["expires_at"] < _at(timedelta(days=config.settings.session_days / 2)):   # in use: keep it alive
        db.execute("UPDATE sessions SET expires_at=? WHERE token_hash=?", (renew, _digest(token)))
    return auth.get_user(row["user_id"])


def end_session(token: str | None) -> None:
    if token:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token),))


def end_all_sessions(user_id: str, keep: str | None = None) -> None:
    db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, _digest(keep) if keep else ""))


# ---------------------------------------------------------------- the account itself

def profile(user: dict) -> dict:
    acc = db.q1("SELECT email, created_at FROM accounts WHERE user_id=?", (user["id"],)) or {}
    return {"email": acc.get("email"), "created_at": acc.get("created_at")}


def update_profile(user: dict, name: str, title: str, department: str) -> dict:
    _require_account(user)
    db.execute("UPDATE users SET name=?, title=?, department=? WHERE id=?",
               (_clean(name, "name", required=True), _clean(title, "job title") or "Requester", _clean(department, "department"), user["id"]))
    db.audit("account.profile_updated", {}, actor_type="user", actor_id=user["id"])
    return auth.get_user(user["id"])


def change_password(user: dict, current: str, new: str, keep_session: str | None) -> None:
    _require_account(user)
    row = db.q1("SELECT password_hash FROM accounts WHERE user_id=?", (user["id"],))
    if not row or not verify_password(current or "", row["password_hash"]):
        raise HTTPException(400, "The current password is not correct.")
    _check_password(new)
    db.execute("UPDATE accounts SET password_hash=? WHERE user_id=?", (hash_password(new), user["id"]))
    end_all_sessions(user["id"], keep=keep_session)   # other browsers are signed out
    db.audit("account.password_changed", {}, actor_type="user", actor_id=user["id"])


def _require_account(user: dict) -> None:
    if user.get("kind") != "account":
        raise HTTPException(400, "Demo personas have no account settings. Create an account to keep your own profile.")


# ---------------------------------------------------------------- password reset

RESET_UNAVAILABLE = ("Password recovery is not available here: this installation cannot send email. On the public demo, "
                     "accounts are temporary, so create a new one. On your own installation, an administrator can switch on "
                     "reset links in the server log for local development (PASSWORD_RESET_LOG_LINKS=true).")


def reset_available() -> bool:
    return config.settings.password_reset_log_links and not config.settings.public_mode


def request_reset(email: str, base_url: str) -> None:
    """Answers the same way for every email. There is no email service: only with PASSWORD_RESET_LOG_LINKS=true (local
    development, never in public mode) is the link written to the server log; otherwise recovery is refused."""
    if not reset_available():
        raise HTTPException(403, RESET_UNAVAILABLE)
    try:
        email = normal_email(email)
    except HTTPException:
        return
    row = db.q1("SELECT user_id, disabled FROM accounts WHERE email=?", (email,))
    if not row or row["disabled"]:
        return
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO password_resets (token_hash, user_id, expires_at) VALUES (?,?,?)",
               (_digest(token), row["user_id"], _at(timedelta(minutes=RESET_MINUTES))))
    db.audit("account.reset_requested", {}, actor_type="user", actor_id=row["user_id"])
    log.warning("Password reset link for user %s (valid %d minutes): %s/?reset=%s",
                row["user_id"], RESET_MINUTES, base_url.rstrip("/"), token)


def reset_password(token: str, new: str) -> None:
    if not reset_available():
        raise HTTPException(403, RESET_UNAVAILABLE)
    row = db.q1("SELECT * FROM password_resets WHERE token_hash=?", (_digest(token or ""),))
    if not row or row["used_at"] or row["expires_at"] < db.now():
        raise HTTPException(400, "This reset link is not valid any more. Ask for a new one.")
    _check_password(new)
    with db.tx():
        db.execute("UPDATE password_resets SET used_at=? WHERE token_hash=?", (db.now(), row["token_hash"]))
        db.execute("UPDATE accounts SET password_hash=? WHERE user_id=?", (hash_password(new), row["user_id"]))
        end_all_sessions(row["user_id"])
    db.audit("account.password_reset", {}, actor_type="user", actor_id=row["user_id"])


# ---------------------------------------------------------------- administration (role 'admin' only)

def _require_account_admin(admin: dict) -> None:
    """Accounts are managed by a registered administrator only: the demo administrator is picked without a password."""
    if auth.is_persona(admin):
        db.audit("rbac.denied", {"perm": "accounts.manage", "persona": True}, actor_type="user", actor_id=admin["id"], ok=False)
        raise HTTPException(403, "Only a registered administrator, signed in with a password, manages accounts.")
    auth.require(admin, "*")


def list_accounts(admin: dict) -> list[dict]:
    _require_account_admin(admin)
    return db.q("SELECT u.id, u.name, u.title, u.department, u.role, a.email, a.disabled, a.created_at "
                "FROM users u JOIN accounts a ON a.user_id = u.id ORDER BY a.created_at DESC")


def update_account(admin: dict, user_id: str, role: str | None = None, department: str | None = None,
                   disabled: bool | None = None) -> dict:
    _require_account_admin(admin)
    target = auth.get_user(user_id)
    if not target or target.get("kind") != "account":
        raise HTTPException(404, "No account with this id.")
    if target["id"] == admin["id"] and (role not in (None, target["role"]) or disabled):
        raise HTTPException(400, "You cannot change your own role or disable yourself. Ask another administrator.")
    changes: dict = {}
    if role is not None and role != target["role"]:
        if role not in auth.ROLE_PERMISSIONS:
            raise HTTPException(400, f"Unknown role '{role}'.")
        db.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))
        changes["role"] = [target["role"], role]
    if department is not None:
        db.execute("UPDATE users SET department=? WHERE id=?", (_clean(department, "department"), user_id))
        changes["department"] = True
    if disabled is not None:
        db.execute("UPDATE accounts SET disabled=? WHERE user_id=?", (int(disabled), user_id))
        if disabled:
            end_all_sessions(user_id)
        changes["disabled"] = bool(disabled)
    if changes:
        db.audit("account.updated", {"user": user_id, **changes}, actor_type="user", actor_id=admin["id"])
    return auth.get_user(user_id)


def make_admin(email: str) -> str:
    """For the server's own command line: the first administrator cannot be made through the web."""
    row = db.q1("SELECT user_id FROM accounts WHERE email=?", (normal_email(email),))
    if not row:
        raise ValueError(f"no account with the email {email}: register it in the app first")
    db.execute("UPDATE users SET role='admin' WHERE id=?", (row["user_id"],))
    db.audit("account.made_admin", {"user": row["user_id"]}, actor_type="system", actor_id="cli")
    return row["user_id"]
