"""Checks made on every request before any route sees it: its size, and whether another site sent it."""

from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .extract import MAX_BYTES

SMALL = 64 * 1024
# The form around the file takes some space too.
UPLOAD = MAX_BYTES + SMALL
# Only this app's own files. No inline script or style, so text from a file can't turn into code.
PAGE_RULES = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "font-src 'self'",
        "img-src 'self'",
        "connect-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ]
)


def from_another_site(headers: Headers) -> bool:
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site not in ("same-origin", "none")
    origin = headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != headers.get("host")


class Guard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        most = UPLOAD if (scope["method"], scope["path"]) == ("POST", "/api/documents") else SMALL
        length = headers.get("content-length", "0")
        seen = 0

        async def counted() -> Message:
            # The header can be missing or wrong, so the bytes are counted too.
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > most:
                raise HTTPException(413, "that is too big")
            return message

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                # The build puts a hash in these names, so a changed file has a new one.
                kept = scope["path"].startswith("/assets/") and message["status"] == 200
                out["Cache-Control"] = "public, max-age=31536000, immutable" if kept else "no-store"
                out["Content-Security-Policy"] = PAGE_RULES
                out["Referrer-Policy"] = "no-referrer"
                out["X-Content-Type-Options"] = "nosniff"
            await send(message)

        if scope["method"] not in ("GET", "HEAD", "OPTIONS") and from_another_site(headers):
            await JSONResponse({"detail": "not from this site"}, 403)(scope, receive, with_headers)
        elif not length.isdigit() or int(length) > most:
            await JSONResponse({"detail": "that is too big"}, 413)(scope, receive, with_headers)
        else:
            await self.app(scope, counted, with_headers)
