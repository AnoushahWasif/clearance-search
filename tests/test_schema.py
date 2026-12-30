"""Setup mistakes that would switch the access rules off without any error."""

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from clearance_search import migrate as migrate_module
from clearance_search.db import UnsafeRoleError, open_pool
from clearance_search.migrate import MigrationError, migrate, migration_files

from .conftest import Urls


def test_every_table_the_app_can_touch_has_forced_rules(superuser: psycopg.Connection) -> None:
    """Fails when a later migration adds a table and forgets its rules."""
    rows = superuser.execute(
        """
        select relname, relrowsecurity and relforcerowsecurity from pg_class
        where relnamespace = 'public'::regnamespace and relkind in ('r', 'p', 'v', 'm', 'f')
          and has_table_privilege('clearance_app', oid, 'select, insert, update, delete')
        """
    ).fetchall()
    assert len(rows) == 7
    assert [name for name, forced in rows if not forced] == []


def test_app_role_has_no_special_powers(superuser: psycopg.Connection) -> None:
    for role in ("clearance_app", "clearance_owner"):
        assert (
            superuser.execute(
                "select rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication"
                " from pg_roles where rolname = %s",
                (role,),
            ).fetchone()
            == (False,) * 5
        )
    assert superuser.execute(
        "select count(*) from pg_auth_members where member = 'clearance_app'::regrole"
    ).fetchone() == (0,)


def test_app_refuses_to_start_as_superuser(urls: Urls) -> None:
    with pytest.raises(UnsafeRoleError):
        open_pool(urls.admin)


def test_app_refuses_to_start_when_its_role_joined_the_owner(urls: Urls, superuser: psycopg.Connection) -> None:
    superuser.execute("grant clearance_owner to clearance_app")
    try:
        with pytest.raises(UnsafeRoleError):
            open_pool(urls.app)
    finally:
        superuser.execute("revoke clearance_owner from clearance_app")


def test_migrating_twice_changes_nothing(urls: Urls, pool: ConnectionPool) -> None:
    assert migrate(urls.admin, urls.app_password) == []


def test_changed_migration_is_refused(urls: Urls) -> None:
    name, body = migration_files()[0]
    with pytest.raises(MigrationError, match="changed after it was applied"):
        migrate(urls.admin, urls.app_password, [(name, body + "-- edit")])


def test_failed_migration_leaves_nothing_behind(urls: Urls, superuser: psycopg.Connection) -> None:
    broken = [("9001_ok.sql", "create table half_done (id int);"), ("9002_bad.sql", "select nope;")]
    with pytest.raises(psycopg.errors.UndefinedColumn):
        migrate(urls.admin, urls.app_password, broken)
    assert superuser.execute("select to_regclass('half_done')").fetchone() == (None,)
    assert superuser.execute("select count(*) from schema_migrations").fetchone() == (len(migration_files()),)


def test_empty_password_is_refused(urls: Urls) -> None:
    with pytest.raises(MigrationError, match="password"):
        migrate(urls.admin, "")


def test_command_line(
    urls: Urls, pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ADMIN_DATABASE_URL", urls.admin)
    monkeypatch.setenv("APP_DB_PASSWORD", urls.app_password)
    migrate_module.main()
    assert capsys.readouterr().out == "nothing to apply\n"
    monkeypatch.setenv("APP_DB_PASSWORD", "")
    with pytest.raises(SystemExit, match="password"):
        migrate_module.main()
    monkeypatch.delenv("APP_DB_PASSWORD")
    with pytest.raises(SystemExit, match="set APP_DB_PASSWORD"):
        migrate_module.main()
