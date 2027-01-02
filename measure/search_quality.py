"""How often the right passage is in the top 5, for word search, meaning search and both, on SQuAD 2.0.

    uv run --env-file .env python measure/search_quality.py

SQuAD 2.0 is by Rajpurkar, Jia and Liang, CC BY-SA 4.0. It is downloaded and checked, not kept in this repository.
"""

import hashlib
import json
import random
import statistics
import time
import urllib.request
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from database import temporary_database
from psycopg_pool import ConnectionPool

from clearance_search.db import as_user, open_pool
from clearance_search.ingest import upload
from clearance_search.model import Embedder, default_folder, download
from clearance_search.search import CANDIDATES, QUERY

URL = "https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v2.0.json"
SHA256 = "80a5225e94905956a6446d296ca1093975c4d3b3260f1d6c8f68bc2ab77182d8"
SEED, QUESTIONS = 20270102, 600
WAYS = {"words": (CANDIDATES, 0), "meaning": (0, CANDIDATES), "both": (CANDIDATES, CANDIDATES)}


def squad(folder: Path) -> list[dict[str, Any]]:
    path = folder / "squad-dev-v2.0.json"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(URL, timeout=60) as response:
            path.write_bytes(response.read())
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise SystemExit("the SQuAD file isn't the one this was written for")
    articles: list[dict[str, Any]] = json.loads(data)["data"]
    return articles


def flat(text: str) -> str:
    return " ".join(text.split())


def with_answers(articles: list[dict[str, Any]]) -> list[tuple[str, str, str, list[str]]]:
    """Question, article title, the text around its answer, and the accepted answers."""
    found = []
    for article in articles:
        for paragraph in article["paragraphs"]:
            for qa in paragraph["qas"]:
                if qa["answers"]:
                    start = qa["answers"][0]["answer_start"]
                    end = start + len(qa["answers"][0]["text"])
                    around = flat(paragraph["context"][max(0, start - 25) : end + 25])
                    found.append((qa["question"], article["title"], around, [a["text"] for a in qa["answers"]]))
    return found


def load_squad(admin_url: str, pool: ConnectionPool, embedder: Embedder, articles: list[dict[str, Any]]) -> UUID:
    """One file per article, shared with one reader, whose id is returned."""
    admin, reader, group = uuid4(), uuid4(), uuid4()
    with psycopg.connect(admin_url) as conn, conn.cursor() as cur:
        cur.executemany("insert into users values (%s, %s)", [(admin, "a@example.com"), (reader, "r@example.com")])
        cur.execute("insert into admins values (%s)", (admin,))
        cur.execute("insert into groups values (%s, 'readers')", (group,))
        cur.execute("insert into user_groups values (%s, %s)", (reader, group))
    for article in articles:
        text = "\n\n".join(p["context"] for p in article["paragraphs"])
        title = article["title"]
        upload(pool, admin, title=title, filename="a.txt", data=text.encode(), groups={group}, embed=embedder.passages)
    return reader


def main() -> None:
    download(default_folder())
    embedder = Embedder(default_folder())
    articles = squad(default_folder())
    with temporary_database() as (admin_url, app_url), open_pool(app_url) as pool:
        reader = load_squad(admin_url, pool, embedder, articles)
        with as_user(pool, reader) as conn:
            rows = conn.execute(
                "select d.title, c.body from chunks c join documents d on d.id = document_id"
            ).fetchall()
        stored = [(title, flat(body)) for title, body in rows]
        sample = random.Random(SEED).sample(with_answers(articles), QUESTIONS)  # noqa: S311 - a repeatable sample
        # A few answers sit right where a passage was split. No search could find those whole.
        usable = [q for q in sample if any(title == q[1] and q[2] in body for title, body in stored)]
        vectors = [str(embedder.question(q[0])) for q in usable]
        print(f"{len(articles)} articles, {len(stored)} passages, {len(usable)} questions")
        print(f"({len(sample) - len(usable)} left out because their answer was split between two passages)\n")
        print("| Search | Right passage first | In the top 5 | Median ms |\n|---|---|---|---|")
        for name, (from_words, from_meaning) in WAYS.items():
            places, took = [], []
            for (question, title, around, _), vector in zip(usable, vectors, strict=True):
                values = {"question": question, "vector": vector, "limit": 5}
                values |= {"from_words": from_words, "from_meaning": from_meaning}
                began = time.perf_counter()
                with as_user(pool, reader) as conn:
                    hits = conn.execute(QUERY, values).fetchall()
                took.append((time.perf_counter() - began) * 1000)
                places.append(next((n for n, h in enumerate(hits, 1) if h[1] == title and around in flat(h[5])), 0))
            first, top = (sum(0 < p <= n for p in places) / len(places) for n in (1, 5))
            print(f"| {name} | {first:.1%} | {top:.1%} | {statistics.median(took):.0f} |", flush=True)


if __name__ == "__main__":
    main()
