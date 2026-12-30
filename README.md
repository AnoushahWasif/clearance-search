# clearance-search

Document search that answers questions with sources, where each person only gets answers from files they may open. PostgreSQL enforces who can read what, so the AI model never sees a file the person asking can't.

Being built. So far: the access rules and the tests that try to get around them, uploading Markdown, text and PDF files, and search by words and by meaning. There is no web page or AI answer yet. The design and threat model are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

One result so far: a vector index looks like the obvious choice for this, but it returned nothing at all when the question was about files the person couldn't open. The numbers, and what I did instead, are in [Why there is no vector index](docs/ARCHITECTURE.md#why-there-is-no-vector-index).

## Run the tests

Needs Docker and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env      # set POSTGRES_PASSWORD, and put it in ADMIN_DATABASE_URL too
docker compose up -d --wait db
uv run --env-file .env pytest
```

The tests make their own database and drop it afterwards. The first run downloads the embedding model (133 MB) into `models/`.

## License

MIT
