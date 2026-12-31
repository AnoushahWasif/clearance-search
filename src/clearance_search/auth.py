"""Passwords, sessions and limits.

python -m clearance_search.auth you@example.com    makes the first admin, using ADMIN_DATABASE_URL
"""

import getpass
import hashlib
import os
import secrets
import sys
import unicodedata
from datetime import timedelta
from threading import BoundedSemaphore
from uuid import UUID

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from psycopg_pool import ConnectionPool

from .db import as_user

SESSION_LASTS = timedelta(hours=12)
# NIST SP 800-63B-4 asks for 15 when the password is the only thing protecting the account.
MIN_PASSWORD, MAX_PASSWORD = 15, 200
ATTEMPT_WINDOW = timedelta(minutes=15)

# OWASP's smallest recommended setting. Each check takes 19 MB, so only a few run at once.
_hasher = PasswordHasher(time_cost=2, memory_cost=19_456, parallelism=1)
_hashing = BoundedSemaphore(4)
_nobody = _hasher.hash(secrets.token_hex(16))


class WrongPasswordError(Exception):
    pass


class WeakPasswordError(Exception):
    pass


class TooManyError(Exception):
    def __init__(self, window: timedelta) -> None:
        super().__init__("too many tries; wait a while")
        self.retry_after = int(window.total_seconds())


def clean_email(email: str) -> str:
    return email.strip().lower()


def hash_password(password: str) -> str:
    password = unicodedata.normalize("NFC", password)
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise WeakPasswordError(f"a password must be {MIN_PASSWORD} to {MAX_PASSWORD} characters")
    with _hashing:
        return _hasher.hash(password)


def matches(password_hash: str, password: str) -> bool:
    try:
        with _hashing:
            return _hasher.verify(password_hash, unicodedata.normalize("NFC", password))
    except (VerificationError, InvalidHashError):
        return False


def limit(pool: ConnectionPool, key: str, most: int, window: timedelta) -> None:
    with pool.connection() as conn:
        row = conn.execute("select count_use(%s, %s)", (key, window)).fetchone()
    if row is None or row[0] > most:
        raise TooManyError(window)


def sign_in(pool: ConnectionPool, email: str, password: str, address: str) -> str:
    """Returns the session token. Every try counts, right or wrong, before the password is looked at."""
    email = clean_email(email)
    who = hashlib.sha256(email.encode()).hexdigest()
    limit(pool, f"address:{address[:100]}", 100, ATTEMPT_WINDOW)
    limit(pool, f"email-address:{who}:{address[:100]}", 10, ATTEMPT_WINDOW)
    # Higher, because anyone can use this one up for somebody else and lock them out.
    limit(pool, f"email:{who}", 50, ATTEMPT_WINDOW)
    return _start(pool, *_check(pool, email, password))


def _check(pool: ConnectionPool, email: str, password: str) -> tuple[UUID, str]:
    with pool.connection() as conn:
        found = conn.execute("select user_id, password_hash from find_sign_in(%s)", (email,)).fetchone()
    # An unknown email takes as long as a wrong password, so the time doesn't say which emails exist.
    if not matches(found[1] if found else _nobody, password) or found is None:
        raise WrongPasswordError("wrong email or password")
    return found[0], found[1]


def _start(pool: ConnectionPool, user_id: UUID, checked_hash: str) -> str:
    token = secrets.token_urlsafe(32)
    with pool.connection() as conn:
        started = conn.execute(
            "select start_session(%s, %s, %s, %s)", (user_id, checked_hash, _digest(token), SESSION_LASTS)
        ).fetchone()
    if started != (True,):
        raise WrongPasswordError("wrong email or password")
    return token


def session_user(pool: ConnectionPool, token: str) -> UUID | None:
    with pool.connection() as conn:
        row = conn.execute("select find_session(%s)", (_digest(token),)).fetchone()
    return row[0] if row else None


def sign_out(pool: ConnectionPool, token: str) -> None:
    with pool.connection() as conn:
        conn.execute("select end_session(%s)", (_digest(token),))


def change_own_password(pool: ConnectionPool, user_id: UUID, current: str, new: str) -> str:
    """Ends every session this person has and returns a token for a new one."""
    limit(pool, f"password:{user_id}", 10, ATTEMPT_WINDOW)
    with as_user(pool, user_id) as conn:
        row = conn.execute("select email from users where id = %s", (user_id,)).fetchone()
    if row is None:
        raise WrongPasswordError("wrong password")
    _check(pool, row[0], current)
    new_hash = hash_password(new)
    with as_user(pool, user_id) as conn:
        conn.execute("select set_password(%s, %s)", (user_id, new_hash))
    return _start(pool, user_id, new_hash)


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def create_admin(admin_url: str, email: str, password: str) -> None:
    email, password_hash = clean_email(email), hash_password(password)
    with psycopg.connect(admin_url) as conn:
        row = conn.execute("insert into users (email) values (%s) returning id", (email,)).fetchone()
        assert row is not None  # noqa: S101 - `returning` on a one-row insert
        conn.execute("insert into admins values (%s)", row)
        conn.execute("insert into sign_ins values (%s, %s)", (row[0], password_hash))


def main() -> None:
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        raise SystemExit("usage: python -m clearance_search.auth you@example.com")
    if not (admin_url := os.environ.get("ADMIN_DATABASE_URL")):
        raise SystemExit("set ADMIN_DATABASE_URL")
    try:
        create_admin(admin_url, sys.argv[1], getpass.getpass("Password: "))
    except WeakPasswordError as error:
        raise SystemExit(str(error)) from None
    except psycopg.errors.UniqueViolation:
        raise SystemExit("that email already has an account") from None
    print("admin created")


if __name__ == "__main__":
    main()
