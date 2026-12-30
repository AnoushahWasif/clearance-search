# clearance-search

Document search that answers questions with sources, where each person only gets answers from files they may open. PostgreSQL enforces who can read what, so the AI model never sees a file the person asking can't.

Being built. So far: the access rules and the tests that try to get around them, uploading Markdown, text and PDF files, search by words and by meaning, and an API with sign-in, groups and limits. There is no web page or AI answer yet. The design and threat model are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

One result so far: a vector index looks like the obvious choice for this, but it returned nothing at all when the question was about files the person couldn't open. The numbers, and what I did instead, are in [Why there is no vector index](docs/ARCHITECTURE.md#why-there-is-no-vector-index).

## Run it

Needs Docker and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env      # set both passwords, and put them in the two database addresses
docker compose up -d --wait db
uv run --env-file .env python -m clearance_search.migrate
uv run --env-file .env python -m clearance_search.model            # downloads the embedding model, 133 MB
uv run --env-file .env python -m clearance_search.auth you@example.com
uv run --env-file .env uvicorn --factory clearance_search.web:from_env
```

## Run the tests

With the database running as above:

```bash
uv run --env-file .env pytest
```

The tests make their own database and drop it afterwards. The first run downloads the embedding model (133 MB) into `models/`.

## License

MIT
