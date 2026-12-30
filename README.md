# clearance-search

Document search that answers questions with sources, where each person only gets answers from files they may open. PostgreSQL enforces who can read what, so the AI model never sees a file the person asking can't.

Being built. So far: the access rules and the tests that try to get around them, and uploading Markdown, text and PDF files. The design and threat model are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Run the tests

Needs Docker and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env      # set POSTGRES_PASSWORD, and put it in ADMIN_DATABASE_URL too
docker compose up -d --wait db
uv run --env-file .env pytest
```

The tests make their own database and drop it afterwards.

## License

MIT
