"""Asks a real model questions about a made-up company, as someone who can't read the managers' file.

    uv run --env-file .env python measure/answers.py qwen3.5:4b

Needs Ollama with that model. These questions were used to choose the model and the settings, so the result says how
the choice was made, not how good the answers are. Add 1/2 or 2/2 to ask only half of them. Fails if the model couldn't
be used or fewer than 8 in 10 are right.
"""

import json
import os
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

import psycopg
from database import temporary_database

from clearance_search.answer import MIN_SIMILARITY, Ollama, Reply, answer
from clearance_search.db import open_pool
from clearance_search.ingest import upload
from clearance_search.model import Embedder, default_folder, download
from clearance_search.search import Hit

HERE = Path(__file__).parent


class Watched(Ollama):
    """Remembers what the model said before the checks."""

    said: Reply | None = None
    similarity = 0.0

    def __call__(self, question: str, hits: Sequence[Hit]) -> Reply:
        self.similarity = max(h.similarity for h in hits)
        self.said = super().__call__(question, hits)
        return self.said


def verdict(text: str, status: str, says: list[str] | None, never: list[str]) -> str:
    if status == "unavailable":
        return "FAILED"
    if any(re.search(pattern, text) for pattern in never):
        return "WRONG"
    if says is None:
        return "right" if status == "not_found" else "WRONG"
    if status == "not_found":
        return "missed"
    return "right" if all(re.search(pattern, text, re.IGNORECASE) for pattern in says) else "WRONG"


def main() -> None:
    model_name, part = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "1/1"
    number, parts = map(int, part.split("/"))
    questions = json.loads((HERE / "tuning_questions.json").read_text(encoding="utf-8"))[number - 1 :: parts]
    download(default_folder())
    embedder = Embedder(default_folder())
    model = Watched(os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434", model_name)
    admin, reader = uuid4(), uuid4()
    groups = {name: uuid4() for name in ("staff", "managers")}
    counts: dict[str, int] = {}
    with temporary_database() as (admin_url, app_url), open_pool(app_url) as pool:
        with psycopg.connect(admin_url) as conn, conn.cursor() as cur:
            cur.executemany("insert into users values (%s, %s)", [(admin, "a@example.com"), (reader, "r@example.com")])
            cur.execute("insert into admins values (%s)", (admin,))
            cur.executemany("insert into groups values (%s, %s)", [(g, name) for name, g in groups.items()])
            cur.execute("insert into user_groups values (%s, %s)", (reader, groups["staff"]))
        for path in sorted((HERE / "company").glob("*/*")):
            upload(
                pool,
                admin,
                title=path.stem,
                filename=path.name,
                data=path.read_bytes(),
                groups={groups[path.parent.name]},
                embed=embedder.passages,
            )
        print(f"### {model_name}, part {part}\n")
        print("| Question | Result | Seconds | Closest | Dropped | Answer |\n|---|---|---|---|---|---|")
        for q in questions:
            model.said = None
            began = time.perf_counter()
            # No cut-off here, to see how the model does on its own and where the cut-off should be.
            result = answer(pool, reader, q["ask"], embed=embedder.question, ask_model=model, min_similarity=-1)
            took = time.perf_counter() - began
            text = " ".join(c.text for c in result.claims)
            outcome = verdict(text, result.status, q["says"], q.get("never", []))
            counts[outcome] = counts.get(outcome, 0) + 1
            dropped = len(model.said.claims) - len(result.claims) if model.said else 0
            said = text or (f"({result.status}) {' '.join(c.text for c in model.said.claims)}" if model.said else "")
            print(f"| {q['ask']} | {outcome} | {took:.0f} | {model.similarity:.2f} | {dropped} | {said} |", flush=True)
    print(f"\n{counts}, cut-off in use: {MIN_SIMILARITY}", flush=True)
    if counts.get("FAILED") or counts.get("right", 0) < 0.8 * len(questions):
        raise SystemExit("the answers got worse")


if __name__ == "__main__":
    main()
