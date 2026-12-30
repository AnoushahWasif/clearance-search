import io
import os
import shutil
import subprocess
import sys
import zlib
from typing import Any

import pytest
from pypdf import PdfReader, PdfWriter

from clearance_search import extract as extract_module
from clearance_search.chunk import Section
from clearance_search.extract import MAX_BYTES, MAX_CHARS, MAX_PAGES, UnreadableFileError, extract, read_file

from . import pdf


def test_text_file() -> None:
    assert read_file("a.txt", b"Hello\r\nthere\rfriend") == [Section("Hello\nthere\nfriend")]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_encodings(encoding: str) -> None:
    assert read_file("a.TXT", "Café سلام".encode(encoding)) == [Section("Café سلام")]


def test_control_characters_are_removed() -> None:
    assert read_file("a.txt", b"pay\x07 roll\x1b[0m\tok") == [Section("pay roll[0m\tok")]


def test_markdown_headings_become_a_path() -> None:
    text = b"Intro\n# Leave\nRules\n## Sick leave ##\nTen days\n## Annual\nTwenty\n# Pay\nMonthly"
    assert [(s.heading, s.text) for s in read_file("a.md", text)] == [
        (None, "Intro"),
        ("Leave", "Rules"),
        ("Leave > Sick leave", "Ten days"),
        ("Leave > Annual", "Twenty"),
        ("Pay", "Monthly"),
    ]


@pytest.mark.parametrize("fence", ["```", "~~~~"])
def test_hash_in_a_code_block_is_not_a_heading(fence: str) -> None:
    text = f"# Setup\n{fence}bash\n# install it\nmake\n{fence}\n# Next\nDone"
    assert [s.heading for s in read_file("a.md", text.encode())] == ["Setup", "Next"]


def test_code_block_that_never_ends_keeps_its_text() -> None:
    [section] = read_file("a.md", b"# Setup\n```\n# one\n# two")
    assert section.text == "```\n# one\n# two"


def test_headings_with_nothing_under_them_are_kept() -> None:
    sections = read_file("a.md", b"# Handbook\n## No smoking\n## Rules\nBe kind\n# End")
    assert [s.text for s in sections] == ["No smoking", "Be kind", "End"]


def test_very_long_heading_is_shortened() -> None:
    [section] = read_file("a.md", b"# " + b"x" * 5000 + b"\nBody")
    assert section.heading == "x" * extract_module.MAX_HEADING


def test_pdf_pages_keep_their_numbers() -> None:
    data = pdf.pages(pdf.text_page("Sick leave is ten days"), pdf.stream(b""), pdf.text_page("Pay is monthly"))
    assert [(s.page, s.text.strip()) for s in read_file("a.pdf", data)] == [
        (1, "Sick leave is ten days"),
        (2, ""),
        (3, "Pay is monthly"),
    ]


def test_joined_letters_in_a_pdf_are_split() -> None:
    assert "o\ufb03ce \ufb01le".translate(extract_module.LIGATURES) == "office file"


def locked_pdf() -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf.pages(pdf.text_page("secret")))))
    writer.encrypt("password", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def looping_pdf() -> bytes:
    return pdf.build([b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [2 0 R] /Count 1 >>"])


def exploding_pdf() -> bytes:
    """300 KB that unpacks to 300 MB."""
    packed = zlib.compress(bytes(300_000_000), 9)
    return pdf.pages(pdf.stream(packed, b"/Filter /FlateDecode"))


BAD_FILES = {
    "empty": ("a.txt", b"", "empty"),
    "only spaces": ("a.txt", b" \n\t ", "no text"),
    "only control characters": ("a.md", b"\x01\x02", "no text"),
    "wrong type": ("a.docx", b"PK", "only .md, .txt and .pdf"),
    "no extension": ("README", b"hi", "only .md, .txt and .pdf"),
    "extension that isn't last": ("a.pdf.exe", b"%PDF-1.4", "only .md, .txt and .pdf"),
    "image called txt": ("a.txt", b"\x89PNG\r\n\x1a\n\0\0", "isn't readable text"),
    "binary called txt": ("a.txt", b"abc\0def", "binary"),
    "old Windows encoding": ("a.txt", "Café".encode("cp1252"), "UTF-8"),
    "cut-off utf-16": ("a.txt", b"\xff\xfea", "isn't readable text"),
    "too many characters": ("a.txt", b"a" * (MAX_CHARS + 1), "characters"),
    "text called pdf": ("a.pdf", b"hello", "isn't a PDF"),
    "pdf header only": ("a.pdf", b"%PDF-1.4\n", "damaged"),
    "cut-off pdf": ("a.pdf", pdf.pages(pdf.text_page("hello"))[:120], "damaged|no text"),
    "scanned pdf": ("a.pdf", pdf.pages(pdf.stream(b"")), "scanned"),
    "locked pdf": ("a.pdf", locked_pdf(), "password"),
    "pdf whose pages contain themselves": ("a.pdf", looping_pdf(), "damaged|no text"),
    "too many pages": ("a.pdf", pdf.pages(*[pdf.stream(b"")] * (MAX_PAGES + 1)), "pages"),
}


@pytest.mark.parametrize("case", BAD_FILES)
def test_bad_file_is_refused_with_a_reason(case: str) -> None:
    filename, data, reason = BAD_FILES[case]
    with pytest.raises(UnreadableFileError, match=reason):
        read_file(filename, data)


def test_too_big_is_refused_without_starting_a_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("started a process"))
    with pytest.raises(UnreadableFileError, match="20 MB"):
        extract("a.txt", b"a" * (MAX_BYTES + 1))


def test_worker_returns_the_same_as_reading_here() -> None:
    data = pdf.pages(pdf.text_page("Sick leave"), pdf.stream(b""))
    assert extract("a.pdf", data) == read_file("a.pdf", data)
    text = "# Café\nسلام 🙂".encode()  # noqa: RUF001
    assert extract("notes.md", text) == read_file("notes.md", text)


def test_worker_passes_the_reason_back() -> None:
    with pytest.raises(UnreadableFileError, match="password"):
        extract("a.pdf", locked_pdf())


def test_exploding_pdf_is_refused() -> None:
    with pytest.raises(UnreadableFileError):
        extract("a.pdf", exploding_pdf())


def test_slow_file_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract_module, "TIMEOUT_S", 0.001)
    with pytest.raises(UnreadableFileError, match="too long"):
        extract("a.txt", b"hello")


def test_worker_that_dies_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "executable", shutil.which("git"))
    with pytest.raises(UnreadableFileError, match="couldn't be read"):
        extract("a.txt", b"hello")


def test_worker_never_gets_the_passwords(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_DATABASE_URL", "postgresql://secret")
    seen: dict[str, str] = {}
    real = subprocess.run

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs["env"])
        return real(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    extract("a.txt", b"hello")
    assert "ADMIN_DATABASE_URL" in os.environ
    assert seen.keys() <= {"SYSTEMROOT"}
