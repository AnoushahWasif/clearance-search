"""Loads a made-up company into a database: one group per folder, files shared with their folder's group."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg_pool import ConnectionPool

from clearance_search.ingest import Embed, upload

HERE = Path(__file__).parent


def files(company: str) -> list[Path]:
    return sorted((HERE / company).glob("*/*"))


def load(
    admin_url: str,
    pool: ConnectionPool,
    paths: Sequence[Path],
    people: Mapping[str, Sequence[str]],
    embed: Embed,
) -> dict[str, UUID]:
    """Returns the id of each person. Their email is their name without spaces, at example.com."""
    groups = {name: uuid4() for name in sorted({g for names in people.values() for g in names})}
    ids = {name: uuid4() for name in people}
    admin = uuid4()
    with psycopg.connect(admin_url) as conn, conn.cursor() as cur:
        cur.executemany(
            "insert into users values (%s, %s)",
            [(admin, "admin@example.com")] + [(i, f"{n.replace(' ', '')}@example.com") for n, i in ids.items()],
        )
        cur.execute("insert into admins values (%s)", (admin,))
        cur.executemany("insert into groups values (%s, %s)", [(g, name) for name, g in groups.items()])
        cur.executemany(
            "insert into user_groups values (%s, %s)", [(ids[n], groups[g]) for n in people for g in people[n]]
        )
    for path in paths:
        upload(
            pool,
            admin,
            title=path.stem,
            filename=path.name,
            data=path.read_bytes(),
            groups={groups[path.parent.name]},
            embed=embed,
        )
    return ids
