"""Times word and meaning search as the app's own role, and counts what a vector index misses under the access rules.

    uv run --env-file .env python measure/index_check.py

Makes its own database and drops it afterwards. The text and vectors are made up: 200 topics, and each file sticks to
one, so what a person can read is bunched together the way it is in a real company.
"""

import os
import secrets
import statistics
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import psycopg
from psycopg.conninfo import make_conninfo

from clearance_search.db import open_pool
from clearance_search.migrate import APP, migrate
from clearance_search.search import search

FILES, CHUNKS_PER_FILE, TOPICS, QUESTIONS, WANTED = 1000, 50, 200, 12, 10
READS = {"5 files": 5, "5%": 50, "50%": 500, "all": 1000}

RULES = {
    "in (subquery)": """document_id in (select dg.document_id from document_groups dg
        join user_groups ug using (group_id) where ug.user_id = (select current_user_id()))""",
    "= any (array)": """document_id = any (array(select dg.document_id from document_groups dg
        join user_groups ug using (group_id) where ug.user_id = (select current_user_id())))""",
}
MEANING = "select document_id, ordinal from chunks order by embedding <=> %s::vector limit 10"
WORDS = """select document_id, ordinal from chunks, to_tsquery('english', %s) q where words @@ q
    order by ts_rank(words, q) desc limit 10"""
FORCE_INDEX = ("enable_seqscan = off", "enable_bitmapscan = off", "enable_sort = off")
WAYS = {
    "exact": (MEANING, ("enable_indexscan = off",)),
    "index": (MEANING, (*FORCE_INDEX, "hnsw.iterative_scan = off")),
    "index, iterative": (MEANING, (*FORCE_INDEX, "hnsw.iterative_scan = strict_order")),
    "words": (WORDS, ()),
}


def unit(rows: np.ndarray) -> np.ndarray:
    scaled: np.ndarray = rows / np.linalg.norm(rows, axis=-1, keepdims=True)
    return scaled


def near(rng: np.random.Generator, centres: np.ndarray) -> np.ndarray:
    return unit(centres + rng.normal(size=centres.shape) * 0.6 / np.sqrt(centres.shape[-1]))


def text(vector: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.5f}" for x in vector) + "]"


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


def fill(conn: psycopg.Connection, rng: np.random.Generator, centres: np.ndarray) -> tuple[dict[str, UUID], str]:
    """File n is about topic n // 5. Each person reads the first files, so the later topics are hidden from them."""
    vocabulary = np.array(["".join(rng.choice(list("bcdfgklmnprstvz"), 6)) for _ in range(5000)])
    common_first = 1 / np.arange(1, 5001)
    people = {name: uuid4() for name in READS}
    groups = {name: uuid4() for name in READS}
    files = [uuid4() for _ in range(FILES)]
    with conn.cursor() as cur:
        cur.executemany("insert into users values (%s, %s)", [(u, f"{u.hex}@example.com") for u in people.values()])
        cur.executemany("insert into groups values (%s, %s)", [(g, g.hex) for g in groups.values()])
        cur.executemany("insert into user_groups values (%s, %s)", [(people[n], groups[n]) for n in READS])
        owner = next(iter(people.values()))
        cur.executemany(
            "insert into documents (id, title, created_by) values (%s, 'x', %s)", [(f, owner) for f in files]
        )
        cur.executemany(
            "insert into document_groups values (%s, %s)",
            [(f, groups[name]) for name, count in READS.items() for f in files[:count]],
        )
        # Mixed up on purpose: in a table loaded file by file, a file's chunks would sit next to each other.
        order = rng.permutation(FILES * CHUNKS_PER_FILE)
        vectors = near(rng, centres[order // CHUNKS_PER_FILE * TOPICS // FILES])
        words = rng.choice(vocabulary, size=(len(order), 170), p=common_first / common_first.sum())
        with cur.copy("copy chunks (document_id, ordinal, body, embedding) from stdin") as copy:
            for n, vector, body in zip(order, vectors, words, strict=True):
                copy.write_row(
                    (files[n // CHUNKS_PER_FILE], int(n % CHUNKS_PER_FILE), " ".join(body.tolist()), text(vector))
                )
    # Common enough that each is in a good share of the chunks, like "policy" in a company's files.
    return people, " | ".join(vocabulary[[40, 50, 60]].tolist())


def scans(plan: dict[str, Any]) -> list[str]:
    name = plan["Node Type"] + (f" {plan['Index Name']}" if "Index Name" in plan else "")
    below = [scan for child in plan.get("Plans", []) for scan in scans(child)]
    return [name, *below] if "Index Name" in plan or plan.get("Relation Name") == "chunks" else below


def ask(app: psycopg.Connection, person: UUID, way: str, asked: str) -> tuple[set[Any], float]:
    with as_person(app, person, way):
        began = time.perf_counter()
        rows = app.execute(WAYS[way][0].encode(), (asked,)).fetchall()
        return set(rows), (time.perf_counter() - began) * 1000


def plan(app: psycopg.Connection, person: UUID, way: str, asked: str) -> str:
    with as_person(app, person, way):
        rows = app.execute(b"explain (format json) " + WAYS[way][0].encode(), (asked,)).fetchall()
    return ", ".join(scans(rows[0][0][0]["Plan"]))


@contextmanager
def as_person(app: psycopg.Connection, person: UUID, way: str) -> Iterator[None]:
    with app.transaction():
        app.execute("select set_config('app.user_id', %s, true)", (str(person),))
        for setting in WAYS[way][1]:
            app.execute(f"set local {setting}".encode())
        yield


def report(app: psycopg.Connection, label: str, person: UUID, questions: list[str], ways: list[str]) -> None:
    exact: list[set[Any]] = []
    for way in ways:
        ask(app, person, way, questions[0])  # warms the cache
        answers = [ask(app, person, way, q) for q in questions]
        found = [rows for rows, _ in answers]
        if way == "exact":
            exact = found
        same = f"{statistics.mean(len(f & e) / WANTED for f, e in zip(found, exact, strict=True)):.0%}" if exact else ""
        counts = [len(f) for f in found]
        print(
            f"| {label} | {way} | {statistics.median(ms for _, ms in answers):.0f} |"
            f" {statistics.mean(counts):.1f} (worst {min(counts)}) | {same} | {plan(app, person, way, questions[0])} |",
            flush=True,
        )


def main() -> None:
    rng = np.random.default_rng(20261231)
    centres = unit(rng.normal(size=(TOPICS, 384)))
    with temporary_database() as (admin_url, app_url), psycopg.connect(admin_url, autocommit=True) as admin:
        people, words = fill(admin, rng, centres)
        began = time.perf_counter()
        # Parallel building needs more shared memory than a container gets by default.
        admin.execute("set max_parallel_maintenance_workers = 0")
        admin.execute("set maintenance_work_mem = '512MB'")
        admin.execute("create index by_meaning on chunks using hnsw (embedding vector_cosine_ops)")
        print(f"Vector index built in {time.perf_counter() - began:.0f} s.")
        admin.execute("create index by_words on chunks using gin (words)")
        admin.execute("vacuum analyze")
        print(
            admin.execute(
                "select proname, proleakproof from pg_proc where proname in ('ts_match_vq', 'uuid_eq')"
            ).fetchall()
        )

        print("\n| Rule | Reads | Question | Search | Median ms | Found of 10 | Same as exact | Reads chunks with |")
        print("|---|---|---|---|---|---|---|---|")
        for rule, condition in RULES.items():
            admin.execute(f"alter policy read_shared on chunks using ({condition})".encode())
            # A prepared query keeps its first plan, so every way after the first would quietly run the same one.
            with psycopg.connect(app_url, prepare_threshold=None) as app:
                for name, count in READS.items():
                    readable = count * TOPICS // FILES
                    for kind, topics in (
                        ("readable topic", range(readable)),
                        ("hidden topic", range(readable, TOPICS)),
                    ):
                        if topics:
                            questions = [text(v) for v in near(rng, centres[rng.choice(topics, QUESTIONS)])]
                            label = f"{rule} | {name} | {kind}"
                            report(app, label, people[name], questions, ["exact", "index", "index, iterative"])
                    report(app, f"{rule} | {name} | common words", people[name], [words] * QUESTIONS, ["words"])

        # The rule is now the one the project uses. It has neither index.
        admin.execute("drop index by_meaning, by_words")
        print("\n| Reads | Whole search, median ms | Slowest ms |")
        print("|---|---|---|")
        with open_pool(app_url) as pool:
            for name in READS:
                took = []
                for _ in range(QUESTIONS * 2):
                    vector = near(rng, centres[rng.integers(TOPICS)]).tolist()
                    began = time.perf_counter()
                    search(pool, people[name], words, embed=lambda _, v=vector: v)
                    took.append((time.perf_counter() - began) * 1000)
                print(f"| {name} | {statistics.median(took):.0f} | {max(took):.0f} |", flush=True)


if __name__ == "__main__":
    main()
