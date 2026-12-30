"""Splits a document's text into chunks. No text is dropped, and no chunk crosses a page or a heading."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

# In characters. English averages about four per token, so MAX stays under the 512 tokens small embedding models read.
TARGET = 1200
MAX = 1600

PARAGRAPH = re.compile(r"\n\s*\n")
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n")


@dataclass(frozen=True)
class Section:
    text: str
    page: int | None = None
    heading: str | None = None


@dataclass(frozen=True)
class Chunk:
    body: str
    page: int | None = None
    heading: str | None = None


def _cut(text: str) -> Iterator[str]:
    """For text with no sentence breaks: at a space if there is one, otherwise mid-word."""
    start = 0
    while len(text) - start > MAX:
        space = text.rfind(" ", start + 1, start + MAX + 1)
        end = space if space > start else start + MAX
        yield text[start:end]
        start = end
    yield text[start:]


def _units(text: str) -> Iterator[tuple[str, str]]:
    """(what joins it to the previous one, text), each at most MAX long."""
    for paragraph in PARAGRAPH.split(text):
        joiner = "\n\n"
        parts = [paragraph] if len(paragraph) <= MAX else SENTENCE.split(paragraph)
        for part in parts:
            for piece in _cut(part):
                if stripped := piece.strip():
                    yield joiner, stripped
                    joiner = " "


def _pack(text: str) -> Iterator[str]:
    current = ""
    for joiner, unit in _units(text):
        if current and len(current) + len(joiner) + len(unit) > TARGET:
            yield current
            current = unit
        else:
            current = current + joiner + unit if current else unit
    if current:
        yield current


def split(sections: Iterable[Section]) -> list[Chunk]:
    return [Chunk(body, s.page, s.heading) for s in sections for body in _pack(s.text)]
