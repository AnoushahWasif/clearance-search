"""A database that exists only while a measurement runs."""

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import make_conninfo

from clearance_search.migrate import APP, migrate


@contextmanager
def temporary_database() -> Iterator[tuple[str, str]]:
    server, name, password = os.environ["ADMIN_DATABASE_URL"], f"measure_{secrets.token_hex(4)}", secrets.token_hex(16)
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f"create database {name}".encode())
        try:
            admin = make_conninfo(server, dbname=name)
            migrate(admin, password)
            yield admin, make_conninfo(admin, user=APP, password=password)
        finally:
            conn.execute(f"drop database {name} with (force)".encode())
