"""Tries to read and change things as people who shouldn't be able to, in plain SQL, with no app code to help."""

from typing import LiteralString
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from psycopg_pool import ConnectionPool

from clearance_search.db import as_user

from .conftest import VECTOR, World

SEARCHES: dict[str, tuple[LiteralString, tuple[object, ...]]] = {
    "everything": ("select document_id from chunks", ()),
    "by words": ("select document_id from chunks where words @@ plainto_tsquery('english', 'salary')", ()),
    "by meaning": ("select document_id from chunks order by embedding <=> %s::vector limit 1000", (VECTOR,)),
    "titles": ("select id from documents", ()),
    "sharing": ("select document_id from document_groups", ()),
}


def ids(conn: psycopg.Connection, query: LiteralString, params: tuple[object, ...] = ()) -> set[UUID]:
    return {row[0] for row in conn.execute(query, params)}


@pytest.mark.parametrize("search", SEARCHES)
def test_everyone_gets_exactly_their_files(pool: ConnectionPool, world: World, search: str) -> None:
    hidden = 0
    for user in world.members.keys() - {world.admin}:
        with as_user(pool, user) as conn:
            assert ids(conn, *SEARCHES[search]) == world.readable(user)
        hidden += len(world.documents) - len(world.readable(user))
    assert hidden > 100, "the test data hides too little to prove anything"


def test_asking_for_hidden_files_by_id_finds_nothing(pool: ConnectionPool, world: World) -> None:
    for user in world.members.keys() - {world.admin}:
        hidden = list(world.documents.keys() - world.readable(user))
        with as_user(pool, user) as conn:
            assert ids(conn, "select document_id from chunks where document_id = any(%s)", (hidden,)) == set()
            assert ids(conn, "select id from documents where id = any(%s)", (hidden,)) == set()


@pytest.mark.parametrize("search", SEARCHES)
def test_the_leak_test_can_catch_a_leak(superuser: psycopg.Connection, world: World, search: str) -> None:
    """With the rules off, the same searches must return hidden files. Otherwise the tests above prove nothing."""
    user = next(u for u in world.members if not world.members[u])
    with superuser.transaction(force_rollback=True):
        for table in ("chunks", "documents", "document_groups"):
            superuser.execute(f"alter table {table} disable row level security".encode())
        superuser.execute("set local role clearance_app")
        superuser.execute("select set_config('app.user_id', %s, true)", (str(user),))
        assert ids(superuser, *SEARCHES[search]) - world.readable(user)


@pytest.mark.parametrize("search", SEARCHES)
def test_no_user_set_shows_nothing(pool: ConnectionPool, world: World, search: str) -> None:
    with pool.connection() as conn:
        assert ids(conn, *SEARCHES[search]) == set()


def test_unknown_user_sees_nothing(pool: ConnectionPool, world: World) -> None:
    with as_user(pool, uuid4()) as conn:
        for query, params in SEARCHES.values():
            assert ids(conn, query, params) == set()


def test_access_does_not_stay_on_a_reused_connection(pool: ConnectionPool, world: World) -> None:
    reader = max(world.members, key=lambda u: len(world.readable(u)))
    with as_user(pool, reader) as conn:
        first = conn.info.backend_pid
        assert ids(conn, "select document_id from chunks")
    with pool.connection() as conn:
        assert conn.info.backend_pid == first
        assert ids(conn, "select document_id from chunks") == set()


def test_access_does_not_stay_after_a_crash(pool: ConnectionPool, world: World) -> None:
    reader = max(world.members, key=lambda u: len(world.readable(u)))

    def crash() -> None:
        with as_user(pool, reader):
            raise RuntimeError

    with pytest.raises(RuntimeError):
        crash()
    with pool.connection() as conn:
        assert ids(conn, "select document_id from chunks") == set()


def test_error_messages_do_not_show_hidden_text(pool: ConnectionPool, world: World) -> None:
    """Casting text to a number fails with the text in the message, so it must never run on a hidden row."""
    nobody = next(u for u in world.members if not world.members[u])
    with as_user(pool, nobody) as conn:
        assert conn.execute("select 1 from chunks where body::integer > 0").fetchall() == []
        assert conn.execute("select 1 from documents where title::integer > 0").fetchall() == []


def test_planner_statistics_are_hidden(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> None:
    """ANALYZE stores sample values from each column, which would include hidden titles."""
    superuser.execute("analyze documents")
    query: LiteralString = "select count(*) from pg_stats where tablename = 'documents'"
    assert superuser.execute(query).fetchone() != (0,)
    reader = max(world.members, key=lambda u: len(world.readable(u)))
    with as_user(pool, reader) as conn:
        assert conn.execute(query).fetchone() == (0,)


def test_turning_row_security_off_fails(pool: ConnectionPool, world: World) -> None:
    with as_user(pool, world.admin) as conn:
        conn.execute("set local row_security = off")
        with pytest.raises(InsufficientPrivilege):
            conn.execute("select * from chunks")


def test_removing_someone_from_a_group_works_at_once(pool: ConnectionPool, world: World) -> None:
    reader = max(world.members, key=lambda u: len(world.readable(u)))
    for group in world.members[reader]:
        with as_user(pool, world.admin) as conn:
            conn.execute("delete from user_groups where user_id = %s and group_id = %s", (reader, group))
    with as_user(pool, reader) as conn:
        assert ids(conn, "select document_id from chunks") == set()
        assert ids(conn, "select id from documents") == set()


def test_admin_sees_titles_but_not_text(pool: ConnectionPool, world: World) -> None:
    with as_user(pool, world.admin) as conn:
        assert ids(conn, "select id from documents") == world.documents.keys()
        assert ids(conn, "select document_id from chunks") == set()


def test_people_see_only_their_own_account_and_groups(pool: ConnectionPool, world: World) -> None:
    for user in world.members.keys() - {world.admin}:
        with as_user(pool, user) as conn:
            assert ids(conn, "select id from users") == {user}
            assert ids(conn, "select user_id from user_groups") <= {user}
            assert ids(conn, "select id from groups") == world.members[user]
            assert ids(conn, "select user_id from admins") == set()


def test_admin_uploads_a_file_and_shares_it(pool: ConnectionPool, world: World) -> None:
    reader = next(u for u in world.members if world.members[u])
    outsider = next(u for u in world.members if not world.members[u] and u != world.admin)
    group = next(iter(world.members[reader]))
    with as_user(pool, world.admin) as conn:
        row = conn.execute(
            "insert into documents (title, created_by) values ('New', %s) returning id", (world.admin,)
        ).fetchone()
        assert row is not None
        conn.execute(
            "insert into chunks (document_id, ordinal, body, embedding) values (%s, 0, 'hello', %s)", (row[0], VECTOR)
        )
        conn.execute("insert into document_groups values (%s, %s)", (row[0], group))
    with as_user(pool, reader) as conn:
        assert row[0] in ids(conn, "select document_id from chunks")
    with as_user(pool, outsider) as conn:
        assert row[0] not in ids(conn, "select document_id from chunks")


def test_deleting_a_file_removes_its_text(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> None:
    doc = next(iter(world.documents))
    with as_user(pool, world.admin) as conn:
        assert conn.execute("delete from documents where id = %s", (doc,)).rowcount == 1
    assert superuser.execute("select count(*) from chunks where document_id = %s", (doc,)).fetchone() == (0,)


EMPLOYEE_WRITES: dict[str, LiteralString] = {
    "join a group": "insert into user_groups select %(me)s, %(group)s",
    "share a file": "insert into document_groups select %(doc)s, %(group)s",
    "add a file": "insert into documents (title, created_by) values ('x', %(me)s)",
    "add text": "insert into chunks (document_id, ordinal, body, embedding) values (%(doc)s, 9, 'x', %(vector)s)",
    "add a group": "insert into groups (name) values ('x')",
    "add a user": "insert into users (email) values ('x@example.com')",
    "become admin": "insert into admins values (%(me)s)",
    "rename a file": "update documents set title = 'x'",
    "change text": "update chunks set body = 'x'",
    "delete text": "delete from chunks",
    "empty a table": "truncate chunks",
    "drop a rule": "drop policy read_shared on chunks",
    "turn rules off": "alter table chunks disable row level security",
    "become the owner": "set role clearance_owner",
    "read migrations": "select * from schema_migrations",
    "make a table": "create table mine (id int)",
}


@pytest.mark.parametrize("attempt", EMPLOYEE_WRITES)
def test_employee_is_refused(pool: ConnectionPool, world: World, attempt: str) -> None:
    me = next(u for u in world.members if world.members[u])
    group = next(g for shared in world.documents.values() for g in shared if g not in world.members[me])
    doc = next(d for d in world.documents if d not in world.readable(me))
    params = {"me": me, "group": group, "doc": doc, "vector": VECTOR}
    with pytest.raises(InsufficientPrivilege), as_user(pool, me) as conn:
        conn.execute(EMPLOYEE_WRITES[attempt], params)


@pytest.mark.parametrize("table", ["documents", "document_groups", "user_groups", "groups"])
def test_employee_deletes_nothing(pool: ConnectionPool, world: World, table: str) -> None:
    """A delete the rules block isn't an error in PostgreSQL. It just finds no rows."""
    me = next(u for u in world.members if world.readable(u))
    with as_user(pool, me) as conn:
        assert conn.execute(sql.SQL("delete from {}").format(sql.Identifier(table))).rowcount == 0


def test_admin_cannot_make_admins_or_sign_as_someone_else(pool: ConnectionPool, world: World) -> None:
    other = next(u for u in world.members if u != world.admin)
    with pytest.raises(InsufficientPrivilege), as_user(pool, world.admin) as conn:
        conn.execute("insert into admins values (%s)", (other,))
    with pytest.raises(InsufficientPrivilege), as_user(pool, world.admin) as conn:
        conn.execute("insert into documents (title, created_by) values ('x', %s)", (other,))


def test_a_temporary_table_cannot_fake_an_admin(pool: ConnectionPool, world: World) -> None:
    """PostgreSQL looks in temporary tables first, so a rule that finds `admins` by name could be handed a fake one."""
    me = next(u for u in world.members if u != world.admin)
    with as_user(pool, me) as conn:
        conn.execute("create temporary table admins (user_id uuid) on commit drop")
        conn.execute("insert into pg_temp.admins values (%s)", (me,))
        assert conn.execute("select is_admin()").fetchone() == (False,)
        assert ids(conn, "select id from documents") == world.readable(me)
