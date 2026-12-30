"""Gets the text out of an uploaded file.

read_file() does the reading. extract() runs it in a separate process, because a file can be built to hang or crash
whatever opens it.
"""

import io
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import PurePath

from pypdf import PdfReader

from .chunk import Section

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 500
MAX_CHARS = 2_000_000
MAX_HEADING = 300
TIMEOUT_S = 60
MEMORY = 1024 * 1024 * 1024

# Everything below space except tab and newline, plus lone surrogates. PostgreSQL refuses \0 and surrogates outright.
UNUSABLE = re.compile("[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")
# PDFs often store these letter pairs as one character, and then a search for "office" misses "o\ufb03ce".
LIGATURES = str.maketrans(
    {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}
)
HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")


class UnreadableFileError(Exception):
    """The message is written for the person who uploaded the file."""


def _clean(text: str) -> str:
    return UNUSABLE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def _decode(data: bytes) -> str:
    # Notepad on Windows can still save UTF-16, and marks it with these two bytes.
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        raise UnreadableFileError("this isn't readable text; save it as UTF-8 and try again") from None
    if "\0" in text:
        raise UnreadableFileError("this looks like a binary file, not text")
    if len(text) > MAX_CHARS:
        raise UnreadableFileError(f"the file has more than {MAX_CHARS:,} characters")
    return _clean(text)


def _markdown(text: str) -> list[Section]:
    sections: list[Section] = []
    path: list[tuple[int, str]] = []
    lines: list[str] = []
    fence = ""

    def close(next_level: int) -> None:
        body = "\n".join(lines).strip()
        if not body and path and next_level <= path[-1][0]:
            # A heading with nothing under it is still text someone wrote.
            body = path[-1][1]
        if body:
            heading = " > ".join(title for _, title in path)[:MAX_HEADING] or None
            sections.append(Section(body, heading=heading))
        lines.clear()

    for line in text.split("\n"):
        mark = FENCE.match(line)
        if mark and not fence:
            fence = mark[1]
        elif mark and mark[1].startswith(fence) and not line[mark.end() :].strip():
            fence = ""
        # `# install` inside a code block is a comment, not a heading.
        found = None if fence or mark else HEADING.fullmatch(line)
        if found and found[2]:
            level = len(found[1])
            close(level)
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, found[2]))
        else:
            lines.append(line)
    close(0)
    return sections


def _pdf(data: bytes) -> list[Section]:
    if b"%PDF-" not in data[:1024]:
        raise UnreadableFileError("this isn't a PDF, even though its name says so")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise UnreadableFileError("this PDF is locked with a password")
        if len(reader.pages) > MAX_PAGES:
            raise UnreadableFileError(f"the PDF has more than {MAX_PAGES} pages")
        sections = []
        total = 0
        for number, page in enumerate(reader.pages, 1):
            text = _clean(page.extract_text()).translate(LIGATURES)
            total += len(text)
            if total > MAX_CHARS:
                raise UnreadableFileError(f"the PDF has more than {MAX_CHARS:,} characters")
            sections.append(Section(text, page=number))
    except UnreadableFileError:
        raise
    except Exception as error:
        # pypdf raises many kinds of error on a damaged file, plain KeyError and RecursionError among them.
        raise UnreadableFileError("this PDF is damaged and can't be read") from error
    return sections


def read_file(filename: str, data: bytes) -> list[Section]:
    """Pages with no text are kept, so the caller can say how many there were."""
    if not data:
        raise UnreadableFileError("the file is empty")
    if len(data) > MAX_BYTES:
        raise UnreadableFileError(f"the file is bigger than {MAX_BYTES // 1024 // 1024} MB")
    match PurePath(filename).suffix.lower():
        case ".pdf":
            sections = _pdf(data)
            if not any(s.text.strip() for s in sections):
                raise UnreadableFileError("this PDF has no text in it; scanned pages aren't supported")
        case ".md" | ".markdown":
            sections = _markdown(_decode(data))
        case ".txt":
            sections = [Section(_decode(data))]
        case _:
            raise UnreadableFileError("only .md, .txt and .pdf files are supported")
    if not any(s.text.strip() for s in sections):
        raise UnreadableFileError("the file has no text in it")
    return sections


def extract(filename: str, data: bytes) -> list[Section]:
    if len(data) > MAX_BYTES:
        return read_file(filename, data)  # refuses it, without copying it to another process first
    # The environment holds the database passwords. Windows needs SYSTEMROOT to start Python at all.
    env = {k: v for k, v in os.environ.items() if k.upper() == "SYSTEMROOT"}
    try:
        done = subprocess.run(  # noqa: S603 - fixed command; the file name is data for the worker, not a shell
            [sys.executable, "-I", "-m", "clearance_search.extract", PurePath(filename).suffix],
            input=data,
            capture_output=True,
            timeout=TIMEOUT_S,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise UnreadableFileError("the file took too long to read") from None
    try:
        reply = json.loads(done.stdout)
    except ValueError:
        # Killed or out of memory, so it never answered.
        raise UnreadableFileError("the file couldn't be read") from None
    if "error" in reply:
        raise UnreadableFileError(reply["error"])
    return [Section(**s) for s in reply["sections"]]


def _worker(suffix: str) -> None:
    if sys.platform != "win32":
        import resource  # doesn't exist on Windows, which gets the time limit only

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    logging.disable()
    try:
        sections = read_file(f"upload{suffix}", sys.stdin.buffer.read())
        reply: dict[str, object] = {"sections": [vars(s) for s in sections]}
    except UnreadableFileError as error:
        reply = {"error": str(error)}
    sys.stdout.write(json.dumps(reply))


if __name__ == "__main__":
    _worker(sys.argv[1])
