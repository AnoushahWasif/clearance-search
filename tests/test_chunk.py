import random

import pytest

from clearance_search.chunk import MAX, TARGET, Chunk, Section, split


def squash(text: str) -> str:
    return "".join(text.split())


def test_short_text_is_one_chunk() -> None:
    assert split([Section("One.\n\nTwo.", page=3, heading="Pay")]) == [Chunk("One.\n\nTwo.", 3, "Pay")]


def test_blank_text_makes_no_chunks() -> None:
    assert split([Section(""), Section(" \n\n\t\n ")]) == []


def test_pages_are_not_mixed() -> None:
    chunks = split([Section("First page.", page=1), Section("Second page.", page=2)])
    assert [(c.body, c.page) for c in chunks] == [("First page.", 1), ("Second page.", 2)]


def test_paragraphs_stay_whole_when_they_fit() -> None:
    paragraphs = [f"{n} " + "word " * 100 + "end." for n in range(10)]
    bodies = [c.body for c in split([Section("\n\n".join(paragraphs))])]
    assert len(bodies) > 1
    assert [p for body in bodies for p in body.split("\n\n")] == paragraphs


def test_long_paragraph_breaks_between_sentences() -> None:
    chunks = split([Section("This is a sentence. " * 300)])
    assert len(chunks) > 1
    assert all(c.body.startswith("This") and c.body.endswith("sentence.") for c in chunks)


def test_text_with_no_spaces_is_still_cut() -> None:
    chunks = split([Section("x" * (MAX * 3 + 5))])
    assert [len(c.body) for c in chunks] == [MAX, MAX, MAX, 5]


@pytest.mark.parametrize("seed", range(30))
def test_nothing_is_lost_or_too_long(seed: int) -> None:
    rng = random.Random(seed)
    alphabet = ["word", "Long" * 40, "end.", "really?", "\n", "\n\n", " \n \n", "\t", "é", "x" * 2000, "سلام", "🙂"]
    text = "".join(rng.choice(alphabet) + rng.choice([" ", ""]) for _ in range(rng.randint(1, 800)))
    chunks = split([Section(text)])
    assert squash("".join(c.body for c in chunks)) == squash(text)
    assert all(0 < len(c.body) <= MAX for c in chunks)


def test_big_document_is_quick() -> None:
    """2 million characters with no breaks. Copying the rest of the text on every cut would make this crawl."""
    chunks = split([Section("ab " * 666_666)])
    assert all(len(c.body) <= MAX for c in chunks)
    assert len(chunks) < 2_000_000 / TARGET * 2
