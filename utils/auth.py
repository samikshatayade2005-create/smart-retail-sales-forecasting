"""
Authentication + audit backend (no Streamlit code here, so it is easy to test).

* Passwords: salted PBKDF2-HMAC-SHA256 (Python standard library), never stored in plain text.
* Every login / failed login / logout / registration is written to `login_audit`.
* Brute-force guard: 5 failed attempts within 15 minutes lock that username for the rest of the window.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from sqlalchemy import text

import config

PBKDF2_ROUNDS = 200_000
MAX_FAILED = 5
LOCK_MINUTES = 15
MIN_PASSWORD_LEN = 8
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.]{3,30}$")


# ---------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------
def hash_password(password: str) -> str:
    """Return 'pbkdf2$rounds$salt$hash' (hex)."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()
    return f"pbkdf2${PBKDF2_ROUNDS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        test = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds)).hex()
        return hmac.compare_digest(test, digest)
    except (ValueError, AttributeError):
        return False


_DUMMY_HASH = hash_password("dummy-password")   # used so unknown usernames cost the same time


# ---------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------
def log_event(event_type: str, username: str, user_id: int | None = None, store_id: int | None = None,
              ip: str | None = None, user_agent: str | None = None, details: str | None = None) -> None:
    """Insert one row into login_audit (never raises: logging must not break the app)."""
    try:
        with config.get_engine().begin() as conn:
            conn.execute(text(
                "INSERT INTO login_audit (user_id, store_id, username_attempted, event_type, ip_address, "
                "user_agent, details) VALUES (:u, :s, :n, :e, :ip, :ua, :d)"),
                {"u": user_id, "s": store_id, "n": username[:50], "e": event_type,
                 "ip": (ip or None) and ip[:64], "ua": (user_agent or None) and user_agent[:255],
                 "d": (details or None) and details[:255]})
    except Exception as exc:  # noqa: BLE001
        print(f"[audit] could not write audit row: {exc}")


# ---------------------------------------------------------------------
# Stores & users
# ---------------------------------------------------------------------
def validate_new_account(username: str, password: str) -> str | None:
    """Return an error message, or None if OK."""
    if not USERNAME_RE.match(username):
        return "Username must be 3-30 characters: letters, numbers, '_' or '.'."
    if len(password) < MIN_PASSWORD_LEN:
        return f"Password must be at least {MIN_PASSWORD_LEN} characters."
    if password.isalpha() or password.isdigit():
        return "Password must mix letters and numbers."
    return None


def username_taken(username: str) -> bool:
    with config.get_engine().connect() as conn:
        return conn.execute(text("SELECT 1 FROM users WHERE username=:u"), {"u": username}).first() is not None


def create_user(username: str, password: str, full_name: str, role: str = "manager",
                store_id: int | None = None, email: str | None = None, conn=None) -> int:
    """Insert a user (optionally inside an existing transaction) and return user_id."""
    if role == "manager" and store_id is None:
        raise ValueError("A manager account must belong to a store.")
    sql = text("INSERT INTO users (store_id, username, full_name, email, password_hash, role) "
               "VALUES (:s, :u, :f, :e, :p, :r)")
    params = {"s": store_id, "u": username, "f": full_name, "e": email, "p": hash_password(password), "r": role}
    if conn is not None:
        return conn.execute(sql, params).lastrowid
    with config.get_engine().begin() as c:
        return c.execute(sql, params).lastrowid


def create_store(store_name: str, city: str | None = None, conn=None) -> int:
    sql = text("INSERT INTO stores (store_name, city) VALUES (:n, :c)")
    if conn is not None:
        return conn.execute(sql, {"n": store_name, "c": city}).lastrowid
    with config.get_engine().begin() as c:
        return c.execute(sql, {"n": store_name, "c": city}).lastrowid


def register_store(store_name: str, city: str, full_name: str, email: str, username: str, password: str,
                   ip: str | None = None, user_agent: str | None = None) -> tuple[bool, str]:
    """Self-registration: creates a NEW store and its manager account in one transaction."""
    err = validate_new_account(username, password)
    if err:
        return False, err
    if not store_name.strip() or not full_name.strip():
        return False, "Store name and your name are required."
    if username_taken(username):
        return False, "That username is already taken."
    try:
        with config.get_engine().begin() as conn:
            sid = create_store(store_name.strip(), city.strip() or None, conn)
            uid = create_user(username, password, full_name.strip(), "manager", sid, email.strip() or None, conn)
    except Exception as exc:  # noqa: BLE001  (e.g. duplicate store name)
        if "uq_store_name" in str(exc) or "Duplicate" in str(exc):
            return False, "A store with that name already exists."
        return False, f"Registration failed: {exc}"
    log_event("REGISTER", username, uid, sid, ip, user_agent, f"new store '{store_name.strip()}'")
    return True, "Account created. You can log in now."


# ---------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------
def _recent_failures(conn, username: str) -> int:
    """Failed attempts for this username since the last success, within the lock window."""
    row = conn.execute(text(
        "SELECT COUNT(*) FROM login_audit WHERE username_attempted=:u AND event_type='LOGIN_FAILED' "
        "AND event_time > DATE_SUB(NOW(), INTERVAL :m MINUTE) "
        "AND event_time > COALESCE((SELECT MAX(event_time) FROM login_audit "
        "WHERE username_attempted=:u AND event_type='LOGIN_SUCCESS'), '1970-01-01')"),
        {"u": username, "m": LOCK_MINUTES}).first()
    return int(row[0])


def authenticate(username: str, password: str, ip: str | None = None,
                 user_agent: str | None = None) -> tuple[dict | None, str]:
    """
    Check credentials. Returns (user_dict, "") on success or (None, error_message).
    Every outcome is written to login_audit.
    """
    username = username.strip()
    with config.get_engine().connect() as conn:
        locked = _recent_failures(conn, username) >= MAX_FAILED
        row = conn.execute(text(
            "SELECT u.user_id, u.store_id, u.username, u.full_name, u.role, u.is_active, u.password_hash, "
            "s.store_name FROM users u LEFT JOIN stores s ON s.store_id = u.store_id WHERE u.username=:u"),
            {"u": username}).mappings().first()

    if locked:
        log_event("LOGIN_FAILED", username, row["user_id"] if row else None, row["store_id"] if row else None,
                  ip, user_agent, "account temporarily locked")
        return None, f"Too many failed attempts. Try again in {LOCK_MINUTES} minutes."

    ok = verify_password(password, row["password_hash"] if row else _DUMMY_HASH)
    if not row or not ok:
        log_event("LOGIN_FAILED", username, row["user_id"] if row else None, row["store_id"] if row else None,
                  ip, user_agent, "wrong password" if row else "unknown username")
        return None, "Invalid username or password."
    if not row["is_active"]:
        log_event("LOGIN_FAILED", username, row["user_id"], row["store_id"], ip, user_agent, "account disabled")
        return None, "This account has been disabled. Contact the administrator."

    with config.get_engine().begin() as conn:
        conn.execute(text("UPDATE users SET last_login_at=NOW(), login_count=login_count+1 WHERE user_id=:i"),
                     {"i": row["user_id"]})
    log_event("LOGIN_SUCCESS", username, row["user_id"], row["store_id"], ip, user_agent, None)
    return {"user_id": row["user_id"], "store_id": row["store_id"], "username": row["username"],
            "full_name": row["full_name"], "role": row["role"], "store_name": row["store_name"]}, ""


def logout(user: dict, ip: str | None = None, user_agent: str | None = None) -> None:
    log_event("LOGOUT", user["username"], user["user_id"], user["store_id"], ip, user_agent)
