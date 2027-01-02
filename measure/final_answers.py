"""Answer quality on questions that weren't used to choose anything.

    uv run --env-file .env python measure/final_answers.py ferries 1/2
    uv run --env-file .env python measure/final_answers.py squad 1/4

ferries: a made-up company the model and the settings never saw before this was written. squad: questions by other
people, from SQuAD 2.0. Runs the app's own settings, cut-off included. Every answer is printed, so the marking can be
checked by eye.
"""

import json
import os
import random
import re
import statistics
import string
import sys
import time
from collections import Counter

from answers import Watched, verdict
from company import HERE, files, load
from database import temporary_database
from search_quality import SEED, load_squad, squad, with_answers

from clearance_search.answer import answer
from clearance_search.db import open_pool
from clearance_search.model import Embedder, default_folder, download
from clearance_search.web import DEFAULT_MODEL

SQUAD_QUESTIONS = 60


def simple(text: str) -> str:
    """SQuAD's own way of comparing: no case, punctuation or articles."""
    text = "".join(c for c in text.lower() if c not in string.punctuation)
    return " ".join(re.sub(r"\b(a|an|the)\b", " ", text).split())


def mark_squad(text: str, status: str, accepted: list[str]) -> str:
    if status != "answered":
        return "FAILED" if status == "unavailable" else "missed"
    return "right" if any(f" {simple(a)} " in f" {simple(text)} " for a in accepted) else "WRONG"


def main() -> None:
    which, (number, parts) = sys.argv[1], map(int, sys.argv[2].split("/"))
    download(default_folder())
    embedder = Embedder(default_folder())
    model = Watched(os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434", DEFAULT_MODEL)
    counts: Counter[str] = Counter()
    times = []
    with temporary_database() as (admin_url, app_url), open_pool(app_url) as pool:
        if which == "ferries":
            company = json.loads((HERE / "ferries.json").read_text(encoding="utf-8"))
            ids = load(admin_url, pool, files("ferries"), company["people"], embedder.passages)
            todo = [(ids[q["as"]], q["as"], q["ask"], q) for q in company["questions"]]
        else:
            articles = squad(default_folder())
            reader = load_squad(admin_url, pool, embedder, articles)
            sample = random.Random(SEED + 1).sample(with_answers(articles), SQUAD_QUESTIONS)  # noqa: S311
            todo = [(reader, title, question, {"accepted": ok}) for question, title, _, ok in sample]
        print(f"### {which}, part {number} of {parts}\n")
        print("| Who or what | Question | Result | Seconds | Dropped claims | Answer |\n|---|---|---|---|---|---|")
        for user, label, question, expected in todo[number - 1 :: parts]:
            model.said = None
            began = time.perf_counter()
            result = answer(pool, user, question, embed=embedder.question, ask_model=model)
            times.append(time.perf_counter() - began)
            text = " ".join(c.text for c in result.claims)
            if which == "ferries":
                outcome = verdict(text, result.status, expected["says"], expected.get("never", []))
                kind = expected.get("why", "answerable")
            else:
                outcome, kind = mark_squad(text, result.status, expected["accepted"]), "answerable"
            counts[f"{kind} {outcome}"] += 1
            kept = {c.text for c in result.claims}
            dropped: list[str] = (
                [c.text for c in model.said.claims if " ".join(c.text.split()) not in kept] if model.said else []
            )
            shown = text if which == "ferries" else f"{text} (accepted: {expected['accepted'][0]})"
            print(
                f"| {label} | {question} | {outcome} | {times[-1]:.0f} | {' '.join(dropped)} | {shown} |",
                flush=True,
            )
    print(f"\nRESULT {which} {json.dumps(counts, sort_keys=True)}, median {statistics.median(times):.0f} s")


if __name__ == "__main__":
    main()
