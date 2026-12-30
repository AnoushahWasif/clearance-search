"""Uploading: read the file, split it, embed it, then save everything in one transaction."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege
from psycopg_pool import ConnectionPool

from .chunk import split
from .db import as_user
from .extract import extract

Embed = Callable[[Sequence[str]], Sequence[Sequence[float]]]
MAX_TITLE = 500


class NotAllowedError(Exception):
    pass


class BadUploadError(Exception):
    pass


@dataclass(frozen=True)
class Uploaded:
    document_id: UUID
    chunks: int
    # Usually scanned pages. The uploader should know these can't be found by searching.
    pages_without_text: list[int]


def upload(
    pool: ConnectionPool,
    user_id: UUID,
    *,
    title: str,
    filename: str,
    data: bytes,
    groups: Collection[UUID],
    embed: Embed,
) -> Uploaded:
    title = " ".join(title.replace("\0", "").split())
    if not 1 <= len(title) <= MAX_TITLE:
        raise BadUploadError(f"the title must be 1 to {MAX_TITLE} characters")
    # The insert below is refused for anyone else too. This saves reading a file for someone who can't upload.
    with as_user(pool, user_id) as conn:
        if conn.execute("select is_admin()").fetchone() != (True,):
            raise NotAllowedError("only an admin can upload files")

    sections = extract(filename, data)
    chunks = split(sections)
    vectors = embed([f"{c.heading}\n{c.body}" if c.heading else c.body for c in chunks])
    rows = [
        (n, c.body, c.page, c.heading, str(list(vector)))
        for n, (c, vector) in enumerate(zip(chunks, vectors, strict=True))
    ]

    try:
        with as_user(pool, user_id) as conn:
            row = conn.execute(
                "insert into documents (title, created_by) values (%s, %s) returning id", (title, user_id)
            ).fetchone()
            assert row is not None  # noqa: S101 - `returning` on a one-row insert
            document_id: UUID = row[0]
            with conn.cursor() as cur:
                cur.executemany(
                    "insert into chunks (document_id, ordinal, body, page, heading, embedding)"
                    " values (%s, %s, %s, %s, %s, %s)",
                    [(document_id, *r) for r in rows],
                )
                cur.executemany(
                    "insert into document_groups (document_id, group_id) values (%s, %s)",
                    [(document_id, g) for g in set(groups)],
                )
    except ForeignKeyViolation:
        raise BadUploadError("one of those groups doesn't exist") from None
    except InsufficientPrivilege:
        # They stopped being an admin while the file was being read.
        raise NotAllowedError("only an admin can upload files") from None
    return Uploaded(document_id, len(rows), [s.page for s in sections if s.page and not s.text.strip()])
