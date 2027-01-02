"""The HTTP API. Every route that touches data runs as the person whose session cookie came with the request."""

import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege, UniqueViolation
from psycopg.rows import class_row
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import AfterValidator, AwareDatetime, BaseModel, StringConstraints, TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.staticfiles import StaticFiles

from . import auth
from .answer import Answer, AskModel, Ollama, answer
from .db import as_user, open_pool
from .extract import UnreadableFileError
from .guard import Guard
from .ingest import BadUploadError, Embed, NotAllowedError, Uploaded, upload
from .model import Embedder, default_folder
from .search import BadQuestionError, EmbedQuestion, Hit, search

# The __Host- prefix makes browsers refuse the cookie unless it is secure and set by this exact host.
COOKIE = "__Host-session"
DEFAULT_MODEL = "qwen3.5:4b"
QUESTIONS_A_MINUTE = 20
UPLOADS_AT_ONCE = 2
# The built web page. Missing until `npm run build` has run in web/; the API works without it.
PAGE = Path(__file__).parent / "page"

Email = Annotated[
    str, StringConstraints(max_length=320, pattern=r"^[^@\s\x00-\x1f]+@[^@\s\x00-\x1f]+$"), AfterValidator(str.lower)
]
Password = Annotated[str, StringConstraints(max_length=auth.MAX_PASSWORD)]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f]*$")
]


class SignIn(BaseModel):
    email: Email
    password: Password


class NewUser(BaseModel):
    email: Email
    password: Password


class NewPassword(BaseModel):
    password: Password


class ChangePassword(BaseModel):
    current: Password
    new: Password


class NewGroup(BaseModel):
    name: Name


class Question(BaseModel):
    question: str


class Asked(BaseModel):
    id: UUID
    user_id: UUID
    asked_at: datetime
    question: str
    document_ids: list[UUID]


class Created(BaseModel):
    id: UUID


class Me(BaseModel):
    id: UUID
    email: str
    is_admin: bool


class Group(BaseModel):
    id: UUID
    name: str


class User(BaseModel):
    id: UUID
    email: str
    groups: list[UUID]


class Document(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    # Only the groups this person may know about: an employee sees their own, an admin sees all.
    groups: list[UUID]


def get_pool(request: Request) -> ConnectionPool:
    pool: ConnectionPool = request.app.state.pool
    return pool


Pool = Annotated[ConnectionPool, Depends(get_pool)]


def signed_in(request: Request, pool: Pool) -> UUID:
    token = request.cookies.get(COOKIE)
    user_id = auth.session_user(pool, token) if token else None
    if user_id is None:
        raise HTTPException(401, "sign in first")
    return user_id


Caller = Annotated[UUID, Depends(signed_in)]


def admin_only(pool: Pool, caller: Caller) -> UUID:
    # The database refuses the changes below for anyone else too. This gives one clear answer for every admin route.
    with as_user(pool, caller) as conn:
        if conn.execute("select is_admin()").fetchone() != (True,):
            raise HTTPException(403, "only an admin can do this")
    return caller


Admin = Annotated[UUID, Depends(admin_only)]


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(auth.SESSION_LASTS.total_seconds()),
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )


def not_found_if(nothing_happened: bool) -> None:
    if nothing_happened:
        raise HTTPException(404, "not found")


def add_session_routes(app: FastAPI) -> None:
    @app.post("/api/session", status_code=204)
    def start(body: SignIn, request: Request, response: Response, pool: Pool) -> None:
        address = request.client.host if request.client else "unknown"
        set_cookie(response, auth.sign_in(pool, body.email, body.password, address))

    @app.delete("/api/session", status_code=204)
    def end(request: Request, response: Response, pool: Pool) -> None:
        if token := request.cookies.get(COOKIE):
            auth.sign_out(pool, token)
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")

    @app.get("/api/me")
    def me(pool: Pool, caller: Caller) -> Me:
        with as_user(pool, caller) as conn, conn.cursor(row_factory=class_row(Me)) as cur:
            found = cur.execute("select id, email, is_admin() from users where id = %s", (caller,)).fetchone()
        if found is None:
            raise HTTPException(401, "sign in first")
        return found

    @app.put("/api/me/password", status_code=204)
    def change_password(body: ChangePassword, response: Response, pool: Pool, caller: Caller) -> None:
        try:
            token = auth.change_own_password(pool, caller, body.current, body.new)
        except auth.WrongPasswordError:
            # Not a 401: this person is still signed in.
            raise HTTPException(422, "that isn't your current password") from None
        set_cookie(response, token)


def add_question_routes(app: FastAPI, embed: EmbedQuestion, ask_model: AskModel) -> None:
    @app.post("/api/ask")
    def ask(body: Question, pool: Pool, caller: Caller) -> Answer:
        auth.limit(pool, f"question:{caller}", QUESTIONS_A_MINUTE, timedelta(minutes=1))
        return answer(pool, caller, body.question, embed=embed, ask_model=ask_model)

    @app.post("/api/search")
    def search_only(body: Question, pool: Pool, caller: Caller) -> list[Hit]:
        auth.limit(pool, f"question:{caller}", QUESTIONS_A_MINUTE, timedelta(minutes=1))
        return search(pool, caller, body.question, embed=embed)

    @app.get("/api/questions")
    def questions(pool: Pool, caller: Admin, before: AwareDatetime | None = None) -> list[Asked]:
        """The newest 200, or the 200 before a time."""
        with as_user(pool, caller) as conn, conn.cursor(row_factory=class_row(Asked)) as cur:
            return cur.execute(
                """
                select id, user_id, asked_at, question, document_ids from questions
                where asked_at < coalesce(%s, 'infinity'::timestamptz) order by asked_at desc, id limit 200
                """,
                (before,),
            ).fetchall()


def add_document_routes(app: FastAPI, embed: Embed) -> None:
    uploading = BoundedSemaphore(UPLOADS_AT_ONCE)
    group_ids = TypeAdapter(list[UUID])

    @app.get("/api/documents")
    def documents(pool: Pool, caller: Caller) -> list[Document]:
        with as_user(pool, caller) as conn, conn.cursor(row_factory=class_row(Document)) as cur:
            return cur.execute(
                """
                select id, title, created_at,
                       array(select group_id from document_groups where document_id = d.id order by 1) as groups
                from documents d order by title, id
                """
            ).fetchall()

    # Reads the form itself: as a parameter, FastAPI would take in the whole file before checking who is sending it.
    @app.post("/api/documents", status_code=201)
    async def add_document(request: Request, pool: Pool, caller: Admin) -> Uploaded:
        if not uploading.acquire(blocking=False):
            raise HTTPException(503, "other files are being read; try again in a minute", {"Retry-After": "60"})
        try:
            async with request.form(max_files=1, max_fields=101) as form:
                file, title = form.get("file"), form.get("title")
                if not isinstance(file, UploadFile) or not isinstance(title, str):
                    raise HTTPException(422, "send a file and a title")
                try:
                    groups = group_ids.validate_python(form.getlist("group"))
                except ValidationError:
                    raise HTTPException(422, "a group must be an id") from None
                data = await file.read()
                return await run_in_threadpool(
                    upload,
                    pool,
                    caller,
                    title=title,
                    filename=file.filename or "",
                    data=data,
                    groups=groups,
                    embed=embed,
                )
        finally:
            uploading.release()

    @app.delete("/api/documents/{document_id}", status_code=204)
    def delete_document(document_id: UUID, pool: Pool, caller: Admin) -> None:
        with as_user(pool, caller) as conn:
            not_found_if(conn.execute("delete from documents where id = %s", (document_id,)).rowcount == 0)

    @app.put("/api/documents/{document_id}/groups/{group_id}", status_code=204)
    def share(document_id: UUID, group_id: UUID, pool: Pool, caller: Admin) -> None:
        with as_user(pool, caller) as conn:
            conn.execute(
                "insert into document_groups (document_id, group_id) values (%s, %s) on conflict do nothing",
                (document_id, group_id),
            )

    @app.delete("/api/documents/{document_id}/groups/{group_id}", status_code=204)
    def unshare(document_id: UUID, group_id: UUID, pool: Pool, caller: Admin) -> None:
        with as_user(pool, caller) as conn:
            done = conn.execute(
                "delete from document_groups where document_id = %s and group_id = %s", (document_id, group_id)
            )
            not_found_if(done.rowcount == 0)


def add_people_routes(app: FastAPI) -> None:
    @app.get("/api/groups")
    def groups(pool: Pool, caller: Caller) -> list[Group]:
        with as_user(pool, caller) as conn, conn.cursor(row_factory=class_row(Group)) as cur:
            return cur.execute("select id, name from groups order by name").fetchall()

    @app.post("/api/groups", status_code=201)
    def add_group(body: NewGroup, pool: Pool, caller: Admin) -> Created:
        with as_user(pool, caller) as conn, conn.cursor(row_factory=class_row(Created)) as cur:
            return cur.execute("insert into groups (name) values (%s) returning id", (body.name,)).fetchall()[0]

    @app.delete("/api/groups/{group_id}", status_code=204)
    def delete_group(group_id: UUID, pool: Pool, caller: Admin) -> None:
        with as_user(pool, caller) as conn:
            not_found_if(conn.execute("delete from groups where id = %s", (group_id,)).rowcount == 0)

    @app.get("/api/users")
    def users(pool: Pool, caller: Admin) -> list[User]:
        with as_user(pool, caller) as conn, conn.cursor(row_factory=class_row(User)) as cur:
            return cur.execute(
                """
                select id, email, array(select group_id from user_groups where user_id = u.id order by 1) as groups
                from users u order by email
                """
            ).fetchall()

    @app.post("/api/users", status_code=201)
    def add_user(body: NewUser, pool: Pool, caller: Admin) -> Created:
        password_hash = auth.hash_password(body.password)
        with as_user(pool, caller) as conn, conn.cursor(row_factory=class_row(Created)) as cur:
            made = cur.execute("insert into users (email) values (%s) returning id", (body.email,)).fetchall()[0]
            conn.execute("select set_password(%s, %s)", (made.id, password_hash))
        return made

    @app.put("/api/users/{user_id}/password", status_code=204)
    def reset_password(user_id: UUID, body: NewPassword, pool: Pool, caller: Admin) -> None:
        if user_id == caller:
            raise HTTPException(409, "change your own password with the current one")
        password_hash = auth.hash_password(body.password)
        with as_user(pool, caller) as conn:
            conn.execute("select set_password(%s, %s)", (user_id, password_hash))

    @app.delete("/api/users/{user_id}/sign-in", status_code=204)
    def remove_sign_in(user_id: UUID, pool: Pool, caller: Admin) -> None:
        if user_id == caller:
            raise HTTPException(409, "you can't remove your own sign-in")
        with as_user(pool, caller) as conn:
            not_found_if(conn.execute("select remove_sign_in(%s)", (user_id,)).fetchone() != (True,))

    @app.put("/api/users/{user_id}/groups/{group_id}", status_code=204)
    def join(user_id: UUID, group_id: UUID, pool: Pool, caller: Admin) -> None:
        with as_user(pool, caller) as conn:
            conn.execute(
                "insert into user_groups (user_id, group_id) values (%s, %s) on conflict do nothing",
                (user_id, group_id),
            )

    @app.delete("/api/users/{user_id}/groups/{group_id}", status_code=204)
    def leave(user_id: UUID, group_id: UUID, pool: Pool, caller: Admin) -> None:
        with as_user(pool, caller) as conn:
            done = conn.execute("delete from user_groups where user_id = %s and group_id = %s", (user_id, group_id))
            not_found_if(done.rowcount == 0)


def add_error_answers(app: FastAPI) -> None:
    def answer(status: int, text: str | None = None) -> Callable[[Request, Exception], JSONResponse]:
        return lambda _, error: JSONResponse({"detail": text or str(error)}, status)

    for kind, status in (
        (auth.WrongPasswordError, 401),
        (NotAllowedError, 403),
        (auth.WeakPasswordError, 422),
        (BadQuestionError, 422),
        (BadUploadError, 422),
        (UnreadableFileError, 422),
    ):
        app.add_exception_handler(kind, answer(status))
    # Fixed texts: PostgreSQL's own messages name tables and values.
    app.add_exception_handler(InsufficientPrivilege, answer(403, "only an admin can do this"))
    app.add_exception_handler(ForeignKeyViolation, answer(404, "not found"))
    app.add_exception_handler(UniqueViolation, answer(409, "that already exists"))
    app.add_exception_handler(PoolTimeout, answer(503, "too busy; try again soon"))

    @app.exception_handler(auth.TooManyError)
    def too_many(_: Request, error: auth.TooManyError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 429, {"Retry-After": str(error.retry_after)})

    @app.exception_handler(RequestValidationError)
    def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # FastAPI's own answer repeats what was sent, passwords included.
        return JSONResponse({"detail": [{"loc": e["loc"], "msg": e["msg"]} for e in error.errors()]}, 422)


def create_app(
    pool: ConnectionPool,
    *,
    embed_passages: Embed,
    embed_question: EmbedQuestion,
    ask_model: AskModel,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    page: Path = PAGE,
) -> FastAPI:
    app = FastAPI(title="clearance-search", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.pool = pool
    app.add_middleware(Guard)
    add_error_answers(app)
    add_session_routes(app)
    add_question_routes(app, embed_question, ask_model)
    add_document_routes(app, embed_passages)
    add_people_routes(app)
    if page.is_dir():
        app.mount("/", StaticFiles(directory=page, html=True))
    return app


def from_env() -> FastAPI:
    """uvicorn --factory clearance_search.web:from_env"""
    if not (url := os.environ.get("DATABASE_URL")):
        raise SystemExit("set DATABASE_URL to the clearance_app login")
    embedder = Embedder(default_folder())
    ask_model = Ollama(
        os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434", os.environ.get("OLLAMA_MODEL") or DEFAULT_MODEL
    )
    pool = open_pool(url)

    @asynccontextmanager
    async def close_pool(_: Any) -> AsyncIterator[None]:
        yield
        pool.close()

    return create_app(
        pool,
        embed_passages=embedder.passages,
        embed_question=embedder.question,
        ask_model=ask_model,
        lifespan=close_pool,
    )
