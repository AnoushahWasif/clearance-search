import os
import random
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool

from clearance_search.db import open_pool
from clearance_search.migrate import APP, migrate
from clearance_search.model import Embedder, default_folder, download

VECTOR = "[" + ",".join(["0.1"] * 384) + "]"


@dataclass(frozen=True)
class Urls:
    admin: str
    app: str
    app_password: str = field(repr=False)


@dataclass
class World:
    """Who is in which group and which file is shared with it, kept in Python to check PostgreSQL against."""

    admin: UUID
    members: dict[UUID, set[UUID]]
    documents: dict[UUID, set[UUID]]
    secret: dict[UUID, str]

    def readable(self, user: UUID) -> set[UUID]:
        return {doc for doc, shared in self.documents.items() if shared & self.members[user]}


@pytest.fixture(scope="session")
def urls() -> Iterator[Urls]:
    server = os.environ.get("ADMIN_DATABASE_URL")
    if not server:
        # Not a skip: a run that quietly left out the leak tests would look like a pass.
        pytest.exit("set ADMIN_DATABASE_URL to a PostgreSQL superuser login (see compose.yaml)", returncode=2)
    name, password = f"clearance_test_{secrets.token_hex(4)}", secrets.token_hex(16)
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f"create database {name}".encode())
        try:
            admin = make_conninfo(server, dbname=name)
            migrate(admin, password)
            yield Urls(admin, make_conninfo(admin, user=APP, password=password), password)
        finally:
            conn.execute(f"drop database {name} with (force)".encode())


@pytest.fixture(scope="session")
def embedder() -> Embedder:
    download(default_folder())
    return Embedder(default_folder())


@pytest.fixture
def superuser(urls: Urls) -> Iterator[psycopg.Connection]:
    with psycopg.connect(urls.admin, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="session")
def pool(urls: Urls) -> Iterator[ConnectionPool]:
    # One connection, so every test reuses the one the previous user had.
    with open_pool(urls.app, max_size=1) as opened:
        yield opened


@pytest.fixture
def world(superuser: psycopg.Connection) -> World:
    """12 people, 6 groups and 40 files, linked at random. Some people are in no group and some files are in none."""
    rng = random.Random(20261230)
    groups = [uuid4() for _ in range(6)]
    users = [uuid4() for _ in range(12)]
    admin = uuid4()
    members = {user: set(rng.sample(groups, rng.randint(0, 3))) for user in users}
    members[users[0]] = set()
    members[admin] = set()
    documents = {uuid4(): set(rng.sample(groups, rng.randint(0, 2))) for _ in range(40)}
    secret = {doc: f"secret-{doc.hex}" for doc in documents}

    with superuser.transaction(), superuser.cursor() as cur:
        cur.execute(
            "truncate users, admins, groups, user_groups, documents, document_groups, chunks,"
            " sign_ins, sessions, use_counts, questions"
        )
        cur.executemany("insert into users values (%s, %s)", [(u, f"{u.hex}@example.com") for u in members])
        cur.execute("insert into admins values (%s)", (admin,))
        cur.executemany("insert into groups values (%s, %s)", [(g, g.hex) for g in groups])
        cur.executemany("insert into user_groups values (%s, %s)", [(u, g) for u in members for g in members[u]])
        cur.executemany(
            "insert into documents (id, title, created_by) values (%s, %s, %s)",
            [(d, f"title {d.hex}", admin) for d in documents],
        )
        cur.executemany(
            "insert into document_groups values (%s, %s)", [(d, g) for d in documents for g in documents[d]]
        )
        cur.executemany(
            "insert into chunks (document_id, ordinal, body, embedding) values (%s, %s, %s, %s)",
            [(d, n, f"salary report {secret[d]}", VECTOR) for d in documents for n in range(2)],
        )
    return World(admin, members, documents, secret)
