from collections.abc import Sequence
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from clearance_search import ingest
from clearance_search.db import as_user
from clearance_search.extract import UnreadableFileError
from clearance_search.ingest import BadUploadError, NotAllowedError, upload

from . import pdf
from .conftest import World


def fake_embed(texts: Sequence[str]) -> list[list[float]]:
    return [[1.0] + [0.0] * 383 for _ in texts]


def put(pool: ConnectionPool, user: UUID, groups: set[UUID], **changes: object) -> ingest.Uploaded:
    options: dict[str, object] = {"title": "Handbook", "filename": "a.md", "data": b"# Leave\nTen days"} | changes
    return upload(pool, user, groups=groups, **{"embed": fake_embed} | options)  # type: ignore[arg-type]


def counts(superuser: psycopg.Connection) -> list[tuple[object, ...]]:
    return superuser.execute(
        "select (select count(*) from documents), (select count(*) from chunks), (select count(*) from document_groups)"
    ).fetchall()


def reader_and_outsider(world: World) -> tuple[UUID, UUID, UUID]:
    reader = next(u for u in world.members if world.members[u])
    group = next(iter(world.members[reader]))
    outsider = next(u for u in world.members if group not in world.members[u] and u != world.admin)
    return reader, outsider, group


def test_only_the_right_people_find_an_uploaded_file(pool: ConnectionPool, world: World) -> None:
    reader, outsider, group = reader_and_outsider(world)
    done = put(pool, world.admin, {group})
    query = "select body, heading, page from chunks where words @@ plainto_tsquery('english', 'leave')"
    with as_user(pool, reader) as conn:
        assert ("Ten days", "Leave", None) in conn.execute(query).fetchall()
    with as_user(pool, outsider) as conn:
        assert conn.execute(query).fetchall() == []
        assert conn.execute("select 1 from documents where id = %s", (done.document_id,)).fetchall() == []


def test_file_shared_with_nobody_is_read_by_nobody(pool: ConnectionPool, world: World) -> None:
    done = put(pool, world.admin, set())
    for user in world.members:
        with as_user(pool, user) as conn:
            assert conn.execute("select 1 from chunks where document_id = %s", (done.document_id,)).fetchall() == []


def test_pdf_reports_pages_with_no_text(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> None:
    data = pdf.pages(pdf.text_page("Ten days"), pdf.stream(b""), pdf.text_page("Monthly"))
    done = put(pool, world.admin, set(), filename="a.pdf", data=data)
    assert (done.chunks, done.pages_without_text) == (2, [2])
    assert superuser.execute(
        "select ordinal, page from chunks where document_id = %s order by 1", (done.document_id,)
    ).fetchall() == [(0, 1), (1, 3)]


def test_embedding_sees_the_heading(pool: ConnectionPool, world: World) -> None:
    seen: list[str] = []

    def spy(texts: Sequence[str]) -> list[list[float]]:
        seen.extend(texts)
        return fake_embed(texts)

    put(pool, world.admin, set(), embed=spy)
    assert seen == ["Leave\nTen days"]


def test_employee_is_refused_before_the_file_is_read(
    pool: ConnectionPool, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest, "extract", lambda *_: pytest.fail("read the file"))
    reader, _, group = reader_and_outsider(world)
    with pytest.raises(NotAllowedError):
        put(pool, reader, {group})


def test_losing_admin_during_an_upload_stops_it(
    pool: ConnectionPool, superuser: psycopg.Connection, world: World
) -> None:
    before = counts(superuser)

    def demote(texts: Sequence[str]) -> list[list[float]]:
        superuser.execute("delete from admins")
        return fake_embed(texts)

    with pytest.raises(NotAllowedError):
        put(pool, world.admin, set(), embed=demote)
    assert counts(superuser) == before


def test_failures_save_nothing(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> None:
    before = counts(superuser)
    with pytest.raises(BadUploadError, match="groups"):
        put(pool, world.admin, {uuid4()})
    with pytest.raises(UnreadableFileError):
        put(pool, world.admin, set(), data=b"")
    with pytest.raises(ValueError, match="shorter"):
        put(pool, world.admin, set(), embed=lambda _: [])
    with pytest.raises(psycopg.DataError):
        put(pool, world.admin, set(), embed=lambda texts: [[1.0]] * len(texts))
    with pytest.raises(psycopg.DataError):
        put(pool, world.admin, set(), embed=lambda texts: [[float("nan")] * 384] * len(texts))
    assert counts(superuser) == before


@pytest.mark.parametrize("title", ["", "  \n", "\0", "x" * 501])
def test_bad_title(pool: ConnectionPool, world: World, title: str) -> None:
    with pytest.raises(BadUploadError, match="title"):
        put(pool, world.admin, set(), title=title)


def test_long_file_is_saved_in_order(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> None:
    text = "\n\n".join(f"Paragraph {n}. " + "word " * 60 for n in range(200))
    done = put(pool, world.admin, set(), filename="a.txt", data=text.encode())
    rows = superuser.execute(
        "select body from chunks where document_id = %s order by ordinal", (done.document_id,)
    ).fetchall()
    assert len(rows) == done.chunks > 10
    assert " ".join(" ".join(body for (body,) in rows).split()) == " ".join(text.split())
