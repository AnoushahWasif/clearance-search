"""The API as a browser sees it: who gets in, who may do what, and what happens on the next request after a change."""

from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import anyio
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg_pool import ConnectionPool
from starlette.types import Message

from clearance_search import auth, web
from clearance_search.answer import Claim, Reply
from clearance_search.db import as_user
from clearance_search.guard import SMALL, UPLOAD
from clearance_search.ingest import BadUploadError
from clearance_search.search import Hit

from .conftest import Urls, World
from .test_ingest import fake_embed, reader_and_outsider

PASSWORD = "correct horse battery"
NEW_PASSWORD = "a different long one"
HASH = auth.hash_password(PASSWORD)
Browser = Callable[..., TestClient]


def email(user: UUID) -> str:
    return f"{user.hex}@example.com"


def first_passage(_: str, __: Sequence[Hit]) -> Reply:
    return Reply(found=True, claims=[Claim(text="It says so.", sources=[1])])


@pytest.fixture
def app(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> FastAPI:
    with superuser.cursor() as cur:
        cur.executemany("insert into sign_ins values (%s, %s)", [(u, HASH) for u in world.members])
    return web.create_app(
        pool, embed_passages=fake_embed, embed_question=lambda _: [0.1] * 384, ask_model=first_passage
    )


@pytest.fixture
def browser(app: FastAPI) -> Iterator[Browser]:
    opened = []

    def open_one(user: UUID | None = None, address: str = "10.0.0.1") -> TestClient:
        client = TestClient(app, base_url="https://search.test", client=(address, 1), raise_server_exceptions=False)
        opened.append(client)
        if user:
            done = client.post("/api/session", json={"email": email(user), "password": PASSWORD})
            assert done.status_code == 204, done.text
        return client

    yield open_one
    for client in opened:
        client.close()


def routes(app: FastAPI) -> list[tuple[str, str]]:
    found = [
        (method, route.path) for route in app.routes if isinstance(route, APIRoute) for method in route.methods or ()
    ]
    assert len(found) == 21
    return found


def filled(path: str) -> str:
    for name in ("document_id", "group_id", "user_id"):
        path = path.replace(f"{{{name}}}", str(uuid4()))
    return path


def titles(client: TestClient) -> set[UUID]:
    return {UUID(d["id"]) for d in client.get("/api/documents").json()}


def found(client: TestClient, question: str = "salary report") -> set[UUID]:
    answer = client.post("/api/search", json={"question": question})
    assert answer.status_code == 200, answer.text
    return {UUID(h["document_id"]) for h in answer.json()}


# Signing in


def test_every_route_needs_a_session(app: FastAPI, browser: Browser) -> None:
    """Fails when a new route forgets to ask who is calling."""
    client = browser()
    client.cookies.set(web.COOKIE, "made-up")
    for method, path in routes(app):
        if path != "/api/session":
            valid = {"question": "x", "name": "x", "email": "a@b", "password": PASSWORD, "current": "x", "new": "x"}
            answer = client.request(method, filled(path), json=valid if method in ("POST", "PUT") else None)
            assert answer.status_code == 401, (method, path, answer.text)


def test_employee_is_refused_on_admin_routes(app: FastAPI, browser: Browser, world: World) -> None:
    client = browser(reader_and_outsider(world)[0])
    open_to_all = {"/api/session", "/api/me", "/api/me/password", "/api/search", "/api/ask"}
    readable = {("GET", "/api/documents"), ("GET", "/api/groups")}
    checked = 0
    for method, path in routes(app):
        if path in open_to_all or (method, path) in readable:
            continue
        valid = {"name": "x", "email": "a@b", "password": PASSWORD}
        answer = client.request(method, filled(path), json=valid if method in ("POST", "PUT") else None)
        assert answer.status_code == 403, (method, path, answer.text)
        checked += 1
    assert checked == 13


def test_cookie_is_locked_down(browser: Browser, world: World) -> None:
    client = browser()
    answer = client.post("/api/session", json={"email": email(world.admin).upper(), "password": PASSWORD})
    cookie = answer.headers["set-cookie"]
    assert cookie.startswith("__Host-session=")
    for part in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=43200"):
        assert part in cookie
    assert "Domain" not in cookie
    assert answer.headers["cache-control"] == "no-store"
    assert client.get("/api/me").json() == {"id": str(world.admin), "email": email(world.admin), "is_admin": True}


def test_unknown_email_and_wrong_password_look_the_same(
    browser: Browser, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = []
    real = auth.matches

    def spy(password_hash: str, password: str) -> bool:
        checked.append(password_hash)
        return real(password_hash, password)

    monkeypatch.setattr(auth, "matches", spy)
    client = browser()
    wrong = client.post("/api/session", json={"email": email(world.admin), "password": "x"})
    unknown = client.post("/api/session", json={"email": "nobody@example.com", "password": "x"})
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json()) == (401, wrong.json())
    # Both did the slow part, with the same settings.
    assert [h.rsplit("$", 2)[0] for h in checked] == [HASH.rsplit("$", 2)[0]] * 2


def test_database_holds_no_token(browser: Browser, superuser: psycopg.Connection, world: World) -> None:
    client = browser(world.admin)
    token = client.cookies[web.COOKIE]
    rows = superuser.execute("select token_hash, s::text from sessions s").fetchall()
    assert len(rows) == 1
    assert token.encode() not in rows[0][0]
    assert browser().get("/api/me", headers={"cookie": f"{web.COOKIE}={rows[0][0].hex()}"}).status_code == 401


def test_sign_out_ends_the_session_itself(browser: Browser, world: World) -> None:
    client = browser(world.admin)
    token = client.cookies[web.COOKIE]
    assert client.delete("/api/session").status_code == 204
    assert client.get("/api/me").status_code == 401
    assert browser().get("/api/me", headers={"cookie": f"{web.COOKIE}={token}"}).status_code == 401
    assert client.delete("/api/session").status_code == 204


def test_session_runs_out(browser: Browser, superuser: psycopg.Connection, world: World) -> None:
    client = browser(world.admin)
    superuser.execute("update sessions set expires_at = now()")
    assert client.get("/api/me").status_code == 401
    browser(world.admin)
    assert superuser.execute("select count(*) from sessions").fetchone() == (1,), "the old one should be cleared out"


def test_app_cannot_read_the_sign_in_tables(pool: ConnectionPool, world: World) -> None:
    for table in ("sign_ins", "sessions", "use_counts"):
        with as_user(pool, world.admin) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql.SQL("select * from {}").format(sql.Identifier(table)))


# Limits


def test_guessing_one_account_is_stopped(browser: Browser, world: World) -> None:
    client = browser()
    guesses = [
        client.post("/api/session", json={"email": email(world.admin), "password": f"guess {n}"}).status_code
        for n in range(12)
    ]
    assert guesses == [401] * 10 + [429] * 2
    right = client.post("/api/session", json={"email": email(world.admin), "password": PASSWORD})
    assert (right.status_code, right.headers["retry-after"]) == (429, "900")
    # The person themselves, somewhere else, still gets in.
    browser(world.admin, address="10.0.0.2")


def test_limit_ends_with_its_window(pool: ConnectionPool, superuser: psycopg.Connection, world: World) -> None:
    window = timedelta(minutes=1)
    auth.limit(pool, "k", 1, window)
    with pytest.raises(auth.TooManyError):
        auth.limit(pool, "k", 1, window)
    superuser.execute("update use_counts set started_at = now() - interval '61 seconds'")
    auth.limit(pool, "k", 1, window)
    superuser.execute("update use_counts set started_at = now() - interval '2 days'")
    auth.limit(pool, "other", 1, window)
    assert superuser.execute("select key from use_counts").fetchall() == [("other",)]


def test_simultaneous_requests_cannot_share_the_last_place(urls: Urls, world: World) -> None:
    def use(_: int) -> int:
        with psycopg.connect(urls.app) as conn:
            row = conn.execute("select count_use('k', interval '1 minute')").fetchone()
            assert row is not None
            return int(row[0])

    with ThreadPoolExecutor(8) as threads:
        assert sorted(threads.map(use, range(24))) == list(range(1, 25))


def test_questions_are_limited_per_person(browser: Browser, world: World) -> None:
    one, other = list(world.members)[:2]
    client = browser(one)
    codes = [client.post("/api/search", json={"question": "x"}).status_code for _ in range(web.QUESTIONS_A_MINUTE + 1)]
    assert codes == [200] * web.QUESTIONS_A_MINUTE + [429]
    assert browser(other).post("/api/search", json={"question": "x"}).status_code == 200


def test_asking_counts_towards_the_same_limit(browser: Browser, world: World) -> None:
    client = browser(reader_and_outsider(world)[0])
    answer = client.post("/api/ask", json={"question": "salary report"}).json()
    assert (answer["status"], answer["claims"]) == ("answered", [{"text": "It says so.", "sources": [1]}])
    assert len(answer["sources"]) == 1
    for _ in range(web.QUESTIONS_A_MINUTE - 1):
        client.post("/api/search", json={"question": "x"})
    assert client.post("/api/ask", json={"question": "x"}).status_code == 429


def test_admin_reads_the_question_log(browser: Browser, world: World) -> None:
    reader = reader_and_outsider(world)[0]
    client, admin = browser(reader), browser(world.admin)
    for question in ("first", "second"):
        client.post("/api/ask", json={"question": question})
    log = admin.get("/api/questions").json()
    assert [(q["user_id"], q["question"]) for q in log] == [(str(reader), "second"), (str(reader), "first")]
    assert set(map(UUID, log[0]["document_ids"])) <= world.readable(reader)
    older = admin.get("/api/questions", params={"before": log[0]["asked_at"]}).json()
    assert [q["question"] for q in older] == ["first"]
    assert admin.get("/api/questions", params={"before": "yesterday"}).status_code == 422


# Access changes


def test_everyone_gets_only_their_files(browser: Browser, world: World) -> None:
    for number, user in enumerate(world.members):
        client = browser(user, address=f"10.0.1.{number}")
        assert found(client) <= world.readable(user)
        assert bool(found(client)) == bool(world.readable(user))
        assert titles(client) == (set(world.documents) if user == world.admin else world.readable(user))


def test_leaving_a_group_applies_to_the_next_request(browser: Browser, world: World) -> None:
    admin = browser(world.admin)
    person = admin.post("/api/users", json={"email": "New@Example.com", "password": PASSWORD}).json()["id"]
    group = admin.post("/api/groups", json={"name": " Finance "}).json()["id"]
    file = {"file": ("a.md", b"# Bonus\nZebra bonuses are paid in May.")}
    done = admin.post("/api/documents", data={"title": "Pay", "group": group}, files=file)
    assert (done.status_code, done.json()["chunks"]) == (201, 1)
    document = UUID(done.json()["document_id"])

    client = browser()
    assert client.post("/api/session", json={"email": "new@example.com", "password": PASSWORD}).status_code == 204
    assert (found(client, "zebra"), titles(client)) == (set(), set())
    for _ in range(2):  # joining twice is fine
        assert admin.put(f"/api/users/{person}/groups/{group}").status_code == 204
    assert (found(client, "zebra"), titles(client)) == ({document}, {document})
    assert client.get("/api/groups").json() == [{"id": group, "name": "Finance"}]
    assert admin.delete(f"/api/users/{person}/groups/{group}").status_code == 204
    assert (found(client, "zebra"), titles(client)) == (set(), set())
    assert admin.delete(f"/api/users/{person}/groups/{group}").status_code == 404

    admin.put(f"/api/users/{person}/groups/{group}")
    assert admin.delete(f"/api/documents/{document}/groups/{group}").status_code == 204
    assert (found(client, "zebra"), titles(client)) == (set(), set())
    admin.put(f"/api/documents/{document}/groups/{group}")
    assert found(client, "zebra") == {document}
    assert admin.delete(f"/api/groups/{group}").status_code == 204
    assert (found(client, "zebra"), titles(client)) == (set(), set())
    assert admin.delete(f"/api/documents/{document}").status_code == 204
    assert document not in titles(admin)


def test_removed_sign_in_is_signed_out_everywhere(browser: Browser, world: World) -> None:
    user = reader_and_outsider(world)[0]
    first, second, admin = browser(user), browser(user), browser(world.admin)
    assert admin.delete(f"/api/users/{user}/sign-in").status_code == 204
    assert [c.get("/api/me").status_code for c in (first, second)] == [401, 401]
    again = first.post("/api/session", json={"email": email(user), "password": PASSWORD})
    assert again.status_code == 401
    assert admin.delete(f"/api/users/{user}/sign-in").status_code == 404
    # An admin can let them back in, with a new password.
    assert admin.put(f"/api/users/{user}/password", json={"password": NEW_PASSWORD}).status_code == 204
    assert first.post("/api/session", json={"email": email(user), "password": NEW_PASSWORD}).status_code == 204


def test_changing_a_password_ends_other_sessions(browser: Browser, world: World) -> None:
    user = reader_and_outsider(world)[0]
    here, elsewhere = browser(user), browser(user)
    change = {"current": "wrong", "new": NEW_PASSWORD}
    assert here.put("/api/me/password", json=change).status_code == 422
    assert here.put("/api/me/password", json={"current": PASSWORD, "new": "short"}).status_code == 422
    assert elsewhere.get("/api/me").status_code == 200
    assert here.put("/api/me/password", json=change | {"current": PASSWORD}).status_code == 204
    assert (here.get("/api/me").status_code, elsewhere.get("/api/me").status_code) == (200, 401)
    old = elsewhere.post("/api/session", json={"email": email(user), "password": PASSWORD})
    assert old.status_code == 401


def test_password_changed_during_sign_in(
    pool: ConnectionPool, superuser: psycopg.Connection, app: FastAPI, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old password is right when it is checked and wrong by the time the session would start."""

    def slow(*_: str) -> bool:
        superuser.execute("update sign_ins set password_hash = 'changed'")
        return True

    monkeypatch.setattr(auth, "matches", slow)
    with pytest.raises(auth.WrongPasswordError):
        auth.sign_in(pool, email(world.admin), PASSWORD, "10.0.0.1")
    assert superuser.execute("select count(*) from sessions").fetchone() == (0,)


def test_employee_cannot_set_passwords_in_sql(pool: ConnectionPool, app: FastAPI, world: World) -> None:
    user = reader_and_outsider(world)[0]
    for query in ("select set_password(%s, 'x')", "select remove_sign_in(%s)"):
        with as_user(pool, user) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(query, (world.admin,))
    with pool.connection() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("select set_password(%s, 'x')", (user,))


def test_removed_person_cannot_put_their_sign_in_back(
    pool: ConnectionPool, superuser: psycopg.Connection, app: FastAPI, world: World
) -> None:
    user = reader_and_outsider(world)[0]
    superuser.execute("delete from sign_ins where user_id = %s", (user,))
    with as_user(pool, user) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("select set_password(%s, 'x')", (user,))


def test_temporary_tables_cannot_fake_a_sign_in(pool: ConnectionPool, app: FastAPI, world: World) -> None:
    user = reader_and_outsider(world)[0]
    with as_user(pool, user) as conn:
        conn.execute("create temp table sessions (token_hash bytea, user_id uuid, expires_at timestamptz)")
        conn.execute("insert into sessions values ('x', %s, 'infinity')", (world.admin,))
        conn.execute("create temp table sign_ins (user_id uuid, password_hash text)")
        assert conn.execute("select find_session('x')").fetchone() == (None,)
        conn.execute("select set_password(%s, 'changed')", (user,))
        assert conn.execute("select count(*) from pg_temp.sign_ins").fetchone() == (0,)
        assert conn.execute("select password_hash from find_sign_in(%s)", (email(user),)).fetchone() == ("changed",)
        conn.execute("drop table pg_temp.sessions, pg_temp.sign_ins")


# Requests that shouldn't get far


def test_page_is_served_with_strict_rules(pool: ConnectionPool, tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<title>hello</title>")
    (tmp_path / "assets" / "a-123.js").write_text("1")
    (tmp_path.parent / "outside.txt").write_text("secret")
    app = web.create_app(
        pool, embed_passages=fake_embed, embed_question=lambda _: [], ask_model=first_passage, page=tmp_path
    )
    with TestClient(app, base_url="https://search.test") as client:
        home, script = client.get("/"), client.get("/assets/a-123.js")
        assert "hello" in home.text
        assert "script-src 'self';" in home.headers["content-security-policy"]
        assert "unsafe" not in home.headers["content-security-policy"]
        assert (home.headers["cache-control"], "immutable" in script.headers["cache-control"]) == ("no-store", True)
        assert client.get("/assets/gone.js").headers["cache-control"] == "no-store"
        assert client.get("/%2e%2e/outside.txt").status_code == 404
        # The page must not swallow the API: a wrong address there is still a plain 404, and real ones still work.
        assert client.get("/api/nothing").status_code == 404
        assert client.get("/api/me").status_code == 401


def test_api_works_without_the_page(pool: ConnectionPool, tmp_path: Path) -> None:
    app = web.create_app(
        pool, embed_passages=fake_embed, embed_question=lambda _: [], ask_model=first_passage, page=tmp_path / "none"
    )
    with TestClient(app, base_url="https://search.test") as client:
        assert client.get("/").status_code == 404
        assert client.get("/api/me").status_code == 401


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"sec-fetch-site": "cross-site"}, 403),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"origin": "https://evil.test"}, 403),
        ({"origin": "null"}, 403),
        ({"sec-fetch-site": "same-origin"}, 200),
        ({"origin": "https://search.test"}, 200),
        ({}, 200),
    ],
)
def test_other_sites_cannot_send_changes(browser: Browser, world: World, headers: dict[str, str], status: int) -> None:
    client = browser(world.admin)
    assert client.post("/api/search", json={"question": "x"}, headers=headers).status_code == status


def test_too_big_is_refused_with_or_without_a_length(browser: Browser, world: World) -> None:
    client = browser(world.admin)

    def pieces(total: int) -> Iterator[bytes]:
        for _ in range(total // 65536 + 1):
            yield b"x" * 65536

    form = {"content-type": "multipart/form-data; boundary=b"}
    assert client.post("/api/session", content=b"x" * (SMALL + 1)).status_code == 413
    assert client.post("/api/session", content=pieces(SMALL)).status_code == 413
    assert client.post("/api/documents", content=b"x" * (UPLOAD + 1), headers=form).status_code == 413
    start = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n\r\n'

    def endless() -> Iterator[bytes]:
        yield start
        yield from pieces(UPLOAD)

    assert client.post("/api/documents", content=endless(), headers=form).status_code == 413


def test_file_is_not_received_from_an_employee(app: FastAPI, browser: Browser, world: World) -> None:
    token = browser(reader_and_outsider(world)[0]).cookies[web.COOKIE]
    statuses = []

    async def receive() -> Message:
        pytest.fail("asked for the file")

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    headers = [
        (b"host", b"search.test"),
        (b"cookie", f"{web.COOKIE}={token}".encode()),
        (b"content-length", b"9000000"),
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/documents",
        "raw_path": b"/api/documents",
        "root_path": "",
        "query_string": b"",
        "scheme": "https",
        "headers": headers,
        "server": ("search.test", 443),
        "client": ("10.0.0.1", 1),
        "http_version": "1.1",
        "asgi": {"version": "3.0"},
    }
    anyio.run(app, scope, receive, send)
    assert statuses == [403]


def test_bad_uploads_get_a_reason(browser: Browser, world: World) -> None:
    client = browser(world.admin)
    good = {"file": ("a.txt", b"hello")}
    assert client.post("/api/documents", data={"title": "x"}).status_code == 422
    assert client.post("/api/documents", files=good).status_code == 422
    assert client.post("/api/documents", data={"title": "x", "group": "nope"}, files=good).status_code == 422
    assert client.post("/api/documents", data={"title": "x", "group": str(uuid4())}, files=good).status_code == 422
    assert client.post("/api/documents", data={"title": "x"}, files={"file": ("a.exe", b"MZ")}).status_code == 422
    assert client.post("/api/documents", json={"title": "x"}).status_code == 422
    assert titles(client) == set(world.documents)


def test_only_a_few_uploads_at_once(
    pool: ConnectionPool, world: World, browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = browser(world.admin)
    inner = []

    def upload(*_: object, **__: object) -> None:
        inner.append(client.post("/api/documents", data={"title": "x"}, files={"file": ("a.txt", b"hi")}).status_code)
        raise BadUploadError("stop here")

    monkeypatch.setattr(web, "upload", upload)
    outer = client.post("/api/documents", data={"title": "x"}, files={"file": ("a.txt", b"hi")})
    assert (inner, outer.status_code) == ([503, 422], 422)
    # The places were given back.
    assert client.post("/api/documents", data={"title": "x"}).status_code == 422


def test_answers_give_nothing_away(browser: Browser, world: World) -> None:
    client = browser(world.admin)
    leaky = client.post("/api/session", json={"email": "not an email", "password": "my secret password"})
    assert leaky.status_code == 422
    assert "my secret password" not in leaky.text
    group = {"name": "Finance"}
    assert client.post("/api/groups", json=group).status_code == 201
    again = client.post("/api/groups", json=group)
    assert (again.status_code, again.json()) == (409, {"detail": "that already exists"})
    nobody = client.put(f"/api/users/{uuid4()}/groups/{uuid4()}")
    assert (nobody.status_code, nobody.json()) == (404, {"detail": "not found"})
    assert client.put(f"/api/users/{uuid4()}/password", json={"password": PASSWORD}).status_code == 404
    assert client.post("/api/search", json={"question": ""}).status_code == 422
    assert client.post("/api/groups", json={"name": "a\0b"}).status_code == 422
    assert client.get("/openapi.json").status_code == 404


def test_admin_cannot_lock_themselves_out(browser: Browser, world: World) -> None:
    client = browser(world.admin)
    assert client.delete(f"/api/users/{world.admin}/sign-in").status_code == 409
    assert client.put(f"/api/users/{world.admin}/password", json={"password": NEW_PASSWORD}).status_code == 409


def test_failed_user_is_not_half_made(browser: Browser, world: World) -> None:
    client = browser(world.admin)
    before = client.get("/api/users").json()
    assert len(before) == len(world.members)
    assert client.post("/api/users", json={"email": "a@b", "password": "short"}).status_code == 422
    assert client.post("/api/users", json={"email": email(world.admin), "password": PASSWORD}).status_code == 409
    assert client.get("/api/users").json() == before


# Starting up


def test_first_admin_command(
    urls: Urls,
    app: FastAPI,
    browser: Browser,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ADMIN_DATABASE_URL", urls.admin)
    monkeypatch.setattr("sys.argv", ["auth", "Boss@Example.com"])
    monkeypatch.setattr("getpass.getpass", lambda _: "short")
    with pytest.raises(SystemExit, match="15 to 200"):
        auth.main()
    monkeypatch.setattr("getpass.getpass", lambda _: PASSWORD)
    auth.main()
    assert capsys.readouterr().out == "admin created\n"
    with pytest.raises(SystemExit, match="already"):
        auth.main()
    client = browser()
    assert client.post("/api/session", json={"email": "boss@example.com", "password": PASSWORD}).status_code == 204
    assert client.get("/api/me").json()["is_admin"] is True
    monkeypatch.delenv("ADMIN_DATABASE_URL")
    with pytest.raises(SystemExit, match="ADMIN_DATABASE_URL"):
        auth.main()
    monkeypatch.setattr("sys.argv", ["auth"])
    with pytest.raises(SystemExit, match="usage"):
        auth.main()


def test_starts_from_settings(urls: Urls, embedder: object, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="DATABASE_URL"):
        web.from_env()
    monkeypatch.setenv("DATABASE_URL", urls.app)
    with TestClient(web.from_env(), base_url="https://search.test") as client:
        assert client.get("/api/me").status_code == 401
