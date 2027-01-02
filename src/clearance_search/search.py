"""Finds the chunks closest to a question, by words and by meaning, among those the person may read."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from psycopg.rows import class_row
from psycopg_pool import ConnectionPool

from .db import as_user

EmbedQuestion = Callable[[str], Sequence[float]]
MAX_QUESTION = 1000
# How many each search adds before the two lists are merged.
CANDIDATES = 50


class BadQuestionError(Exception):
    pass


@dataclass(frozen=True)
class Hit:
    document_id: UUID
    title: str
    ordinal: int
    page: int | None
    heading: str | None
    body: str
    # Cosine similarity to the question. The order comes from both searches, so this isn't always falling.
    similarity: float
    matched_words: bool


# One statement, so both searches and the titles see the same access rules even if someone changes them meanwhile.
#
# plainto_tsquery wants every word to be there, which a full question almost never gets, so its "and" and "followed by"
# become "or".
#
# A place in each list counts 1 / (60 + place). The two scores can't be added directly: they aren't on the same scale.
QUERY = """
with asked as materialized (
    select %(vector)s::vector as meaning,
           regexp_replace(plainto_tsquery('english', %(question)s)::text, ' (&|<[-0-9]+>) ', ' | ', 'g')::tsquery
               as words
),
by_words as (
    select document_id, ordinal, row_number() over () as place
    from (
        select c.document_id, c.ordinal
        from chunks c, asked
        where c.words @@ asked.words
        order by ts_rank(c.words, asked.words) desc, c.document_id, c.ordinal
        limit %(from_words)s
    ) best
),
by_meaning as (
    select document_id, ordinal, row_number() over () as place
    from (
        select c.document_id, c.ordinal
        from chunks c, asked
        order by c.embedding <=> asked.meaning, c.document_id, c.ordinal
        limit %(from_meaning)s
    ) best
)
select document_id, d.title, ordinal, c.page, c.heading, c.body,
       1 - (c.embedding <=> asked.meaning) as similarity,
       w.place is not null as matched_words
from by_words w
full join by_meaning m using (document_id, ordinal)
join chunks c using (document_id, ordinal)
join documents d on d.id = document_id
cross join asked
order by coalesce(1.0 / (60 + w.place), 0) + coalesce(1.0 / (60 + m.place), 0) desc, document_id, ordinal
limit %(limit)s
"""


def search(pool: ConnectionPool, user_id: UUID, question: str, *, embed: EmbedQuestion, limit: int = 8) -> list[Hit]:
    # Half of a broken emoji can't be sent to the database, and neither can a null character.
    question = " ".join(question.encode("utf-8", "ignore").decode().replace("\0", " ").split())
    if not 1 <= len(question) <= MAX_QUESTION:
        raise BadQuestionError(f"a question must be 1 to {MAX_QUESTION} characters")
    values = {"question": question, "vector": str(list(embed(question))), "limit": limit}
    values |= {"from_words": CANDIDATES, "from_meaning": CANDIDATES}
    with as_user(pool, user_id) as conn, conn.cursor(row_factory=class_row(Hit)) as cur:
        hits = cur.execute(QUERY, values).fetchall()
        # In the same transaction, so nobody is shown anything that isn't in the log.
        conn.execute(
            "insert into questions (user_id, question, document_ids) values (%s, %s, %s)",
            (user_id, question, list(dict.fromkeys(h.document_id for h in hits))),
        )
        return hits
