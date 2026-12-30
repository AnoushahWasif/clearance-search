"""The only way the app talks to the database: as one user, for one transaction."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool


class UnsafeRoleError(Exception):
    pass


def check_role(conn: psycopg.Connection) -> None:
    """Refuses a login that row-level security doesn't apply to, such as postgres put in the wrong setting."""
    row = conn.execute(
        """
        select r.rolsuper or r.rolbypassrls,
               exists (select from pg_class c where pg_has_role(r.oid, c.relowner, 'member')
                       and c.relnamespace = 'public'::regnamespace)
        from pg_roles r where r.rolname = session_user
        """
    ).fetchone()
    if row is None or row[0] or row[1]:
        raise UnsafeRoleError("this database login can get around the access rules; use clearance_app")


def open_pool(app_url: str, max_size: int = 5) -> ConnectionPool:
    pool = ConnectionPool(app_url, min_size=1, max_size=max_size, open=False)
    try:
        pool.open(wait=True, timeout=15)
        with pool.connection() as conn:
            check_role(conn)
    except BaseException:
        pool.close()
        raise
    return pool


@contextmanager
def as_user(pool: ConnectionPool, user_id: UUID) -> Iterator[psycopg.Connection]:
    with pool.connection() as conn, conn.transaction():
        # `true` drops the setting when the transaction ends, so the next person to get this connection starts clean.
        conn.execute("select set_config('app.user_id', %s, true)", (str(user_id),))
        yield conn
