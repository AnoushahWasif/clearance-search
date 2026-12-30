from collections.abc import Sequence
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from clearance_search.db import as_user
from clearance_search.ingest import upload
from clearance_search.model import Embedder
from clearance_search.search import MAX_QUESTION, BadQuestionError, Hit, search

from .conftest import World
from .test_ingest import reader_and_outsider


def axis(n: int, m: int | None = None) -> list[float]:
    """A vector pointing along one axis, or halfway between two."""
    vector = [0.0] * 384
    vector[n] = 1.0
    if m is not None:
        vector[m] = 1.0
    return vector


def add(
    pool: ConnectionPool, world: World, groups: set[UUID], text: str, vector: list[float], title: str = "T"
) -> UUID:
    def embed(texts: Sequence[str]) -> list[list[float]]:
        return [vector] * len(texts)

    done = upload(pool, world.admin, title=title, filename="a.txt", data=text.encode(), groups=groups, embed=embed)
    return done.document_id


def ask(
    pool: ConnectionPool, user: UUID, question: str, vector: list[float] | None = None, limit: int = 8
) -> list[Hit]:
    return search(pool, user, question, embed=lambda _: vector or axis(0), limit=limit)


def test_nobody_is_shown_a_hidden_file(pool: ConnectionPool, world: World) -> None:
    """Every person asks for every file by the exact words and the exact vector in it."""
    asked = 0
    for user in world.members:
        allowed = world.readable(user)
        for document, secret in world.secret.items():
            hits = ask(pool, user, f"salary report {secret}", [0.1] * 384, limit=50)
            assert {h.document_id for h in hits} <= allowed
            assert all(world.secret[h.document_id] in h.body for h in hits)
            assert (document in {h.document_id for h in hits}) == (document in allowed)
            asked += 1
    assert asked == 13 * 40


def test_the_check_above_can_fail(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> None:
    nobody = next(u for u in world.members if not world.readable(u))
    superuser.execute("alter table chunks no force row level security, disable row level security")
    superuser.execute("alter table documents no force row level security, disable row level security")
    try:
        assert ask(pool, nobody, "salary report")
    finally:
        superuser.execute("alter table chunks enable row level security, force row level security")
        superuser.execute("alter table documents enable row level security, force row level security")
    assert ask(pool, nobody, "salary report") == []


def test_admin_sees_no_text_without_a_group(pool: ConnectionPool, world: World) -> None:
    assert ask(pool, world.admin, "salary report", [0.1] * 384) == []


def test_removed_access_applies_to_the_next_question(
    pool: ConnectionPool, superuser: psycopg.Connection, world: World
) -> None:
    reader, _, group = reader_and_outsider(world)
    document = add(pool, world, {group}, "zebra crossing", axis(0))
    assert ask(pool, reader, "zebra")[0].document_id == document
    superuser.execute("delete from user_groups where user_id = %s and group_id = %s", (reader, group))
    assert document not in {h.document_id for h in ask(pool, reader, "zebra", limit=50)}


def test_found_by_both_beats_found_by_one(pool: ConnectionPool, world: World) -> None:
    reader, _, group = reader_and_outsider(world)
    meaning = add(pool, world, {group}, "unrelated text", axis(0))
    both = add(pool, world, {group}, "zebra crossing", axis(0, 1))
    words = add(pool, world, {group}, "zebra zebra zebra", axis(2))
    hits = {h.document_id: h for h in ask(pool, reader, "zebra", limit=50)}
    order = list(hits)
    assert order[0] == both
    assert {meaning, words} <= set(order)
    assert (hits[both].matched_words, hits[meaning].matched_words, hits[words].matched_words) == (True, False, True)
    assert hits[meaning].similarity == pytest.approx(1)
    assert hits[both].similarity == pytest.approx(0.7071, abs=1e-3)
    assert hits[words].similarity == pytest.approx(0)


def test_hit_says_where_it_came_from(pool: ConnectionPool, world: World) -> None:
    reader, _, group = reader_and_outsider(world)
    upload(
        pool,
        world.admin,
        title="Handbook",
        filename="a.md",
        data=b"# Zebras\nKeep them out of the office.",
        groups={group},
        embed=lambda texts: [axis(0)] * len(texts),
    )
    hit = ask(pool, reader, "zebras")[0]
    assert (hit.title, hit.heading, hit.page, hit.ordinal) == ("Handbook", "Zebras", None, 0)
    assert hit.body == "Keep them out of the office."


@pytest.mark.parametrize(
    "question",
    [
        "What does the policy say about a zebra?",
        "zebra-crossing",
        "zebra & !salary | (",
        "'zebra' <-> \\ :* 'x''y",
        "ZEBRA\0\n\tplease",
        "zebra \ud83d",
        "zebra https://example.com/a?b=c&d=e person@example.com",
        "zebra'; drop table chunks; --",
    ],
)
def test_words_are_found_in_an_untidy_question(pool: ConnectionPool, world: World, question: str) -> None:
    reader, _, group = reader_and_outsider(world)
    document = add(pool, world, {group}, "A zebra lives here", axis(5))
    assert [h.document_id for h in ask(pool, reader, question, limit=50) if h.matched_words and "zebra" in h.body] == [
        document
    ]


@pytest.mark.parametrize("question", ["the of and", "???", "\U0001f600", "qqqqzzzz"])
def test_question_with_no_usable_words_still_searches_by_meaning(
    pool: ConnectionPool, world: World, question: str
) -> None:
    reader, _, group = reader_and_outsider(world)
    document = add(pool, world, {group}, "A zebra lives here", axis(7))
    hits = ask(pool, reader, question, axis(7))
    assert hits[0].document_id == document
    assert not any(h.matched_words for h in hits)


@pytest.mark.parametrize("question", ["", " \n\t", "\0", "\ud83d", "x" * (MAX_QUESTION + 1)])
def test_bad_question_is_refused_before_any_work(pool: ConnectionPool, world: World, question: str) -> None:
    with pytest.raises(BadQuestionError):
        search(pool, world.admin, question, embed=lambda _: pytest.fail("embedded it"))


def test_longest_question_is_accepted(pool: ConnectionPool, world: World) -> None:
    reader, _, _ = reader_and_outsider(world)
    assert ask(pool, reader, ("salary " * MAX_QUESTION)[:MAX_QUESTION])


def test_limit_and_order_are_the_same_every_time(pool: ConnectionPool, world: World) -> None:
    reader = max(world.members, key=lambda u: len(world.readable(u)))
    first = ask(pool, reader, "salary report", [0.1] * 384, limit=5)
    assert len(first) == 5
    assert all(ask(pool, reader, "salary report", [0.1] * 384, limit=5) == first for _ in range(3))


def test_access_rule_can_use_the_primary_key(pool: ConnectionPool, world: World) -> None:
    """Otherwise every question reads every chunk in the company. Scans are turned off as this table is tiny."""
    reader, _, _ = reader_and_outsider(world)
    with as_user(pool, reader) as conn:
        conn.execute("set local enable_seqscan = off")
        plan = "\n".join(line for (line,) in conn.execute("explain select body from chunks").fetchall())
    assert "Index Cond: (document_id = ANY" in plan, plan


def test_there_is_no_vector_index(superuser: psycopg.Connection) -> None:
    """It can return nothing at all to someone whose files are far from the question. See measure/index_check.py."""
    indexes = [d for (d,) in superuser.execute("select indexdef from pg_indexes where tablename = 'chunks'")]
    assert len(indexes) == 1
    assert "(document_id, ordinal)" in indexes[0]


def test_with_the_real_model(pool: ConnectionPool, world: World, embedder: Embedder) -> None:
    reader, outsider, group = reader_and_outsider(world)
    text = (
        b"# Time off\nFull-time staff receive 25 days of paid annual leave.\n\n"
        b"# Equipment\nReport lost or missing laptops to IT security within one hour.\n\n"
        b"# Food\nThe canteen is open from eight until three."
    )
    done = upload(
        pool, world.admin, title="Handbook", filename="a.md", data=text, groups={group}, embed=embedder.passages
    )
    hits = search(pool, reader, "How much holiday do I get?", embed=embedder.question)
    assert (hits[0].document_id, hits[0].heading) == (done.document_id, "Time off")
    hidden = search(pool, outsider, "How much holiday do I get?", embed=embedder.question, limit=50)
    assert done.document_id not in {h.document_id for h in hidden}
