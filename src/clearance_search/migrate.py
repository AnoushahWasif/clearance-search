"""Creates the two database roles and applies the SQL files in migrations/, in order."""

import hashlib
import os
from importlib.resources import files

import psycopg
from psycopg import sql

OWNER = "clearance_owner"
APP = "clearance_app"
LOCK = 7_301_944


class MigrationError(Exception):
    pass


def migration_files() -> list[tuple[str, str]]:
    folder = files("clearance_search") / "migrations"
    return sorted((f.name, f.read_text(encoding="utf-8")) for f in folder.iterdir() if f.name.endswith(".sql"))


def prepare_roles(conn: psycopg.Connection, app_password: str) -> None:
    existing = {name for (name,) in conn.execute("select rolname from pg_roles")}
    for role in (OWNER, APP):
        if role not in existing:
            conn.execute(sql.SQL("create role {}").format(sql.Identifier(role)))
    limits = sql.SQL("nosuperuser nobypassrls nocreatedb nocreaterole noreplication noinherit")
    conn.execute(sql.SQL("alter role {} nologin {}").format(sql.Identifier(OWNER), limits))
    # Hashed here, so the plain password can't end up in the server's log.
    hashed = conn.pgconn.encrypt_password(app_password.encode(), APP.encode(), b"scram-sha-256").decode()
    conn.execute(sql.SQL("alter role {} login {} password {}").format(sql.Identifier(APP), limits, sql.Literal(hashed)))


def migrate(admin_url: str, app_password: str, migrations: list[tuple[str, str]] | None = None) -> list[str]:
    """Applies what's missing, all in one transaction. Returns the names it applied."""
    if not app_password:
        raise MigrationError("the app role needs a password")
    applied = []
    with psycopg.connect(admin_url) as conn:
        conn.execute("select pg_advisory_xact_lock(%s)", (LOCK,))
        prepare_roles(conn, app_password)
        conn.execute("create extension if not exists vector")
        conn.execute(sql.SQL("grant create, usage on schema public to {}").format(sql.Identifier(OWNER)))
        conn.execute(sql.SQL("grant usage on schema public to {}").format(sql.Identifier(APP)))
        conn.execute(sql.SQL("set local role {}").format(sql.Identifier(OWNER)))
        conn.execute("create table if not exists schema_migrations (name text primary key, sha256 text not null)")
        done: dict[str, str] = dict(conn.execute("select name, sha256 from schema_migrations").fetchall())
        for name, body in migration_files() if migrations is None else migrations:
            digest = hashlib.sha256(body.encode()).hexdigest()
            if name in done:
                if done[name] != digest:
                    raise MigrationError(f"{name} changed after it was applied; add a new file instead")
                continue
            conn.execute(body.encode())
            conn.execute("insert into schema_migrations values (%s, %s)", (name, digest))
            applied.append(name)
    return applied


def main() -> None:
    try:
        applied = migrate(os.environ["ADMIN_DATABASE_URL"], os.environ["APP_DB_PASSWORD"])
    except KeyError as missing:
        raise SystemExit(f"set {missing.args[0]}") from None
    except MigrationError as error:
        raise SystemExit(str(error)) from None
    print("\n".join(applied) or "nothing to apply")


if __name__ == "__main__":
    main()
