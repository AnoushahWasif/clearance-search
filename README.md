# clearance-search

Document search that answers questions with sources, where each person only gets answers from files they may open. PostgreSQL enforces who can read what, so the AI model never sees a file the person asking can't.

Being built. So far: the access rules and the tests that try to get around them, uploading Markdown, text and PDF files, search by words and by meaning, sign-in, groups and limits, answers from a local AI model with their sources checked, and a web page for all of it. Left to do: screenshots and final fixes. The design and threat model are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

| Measured | Result |
|---|---|
| Leaks when people ask about files they can't open | 0 in 572 questions |
| Right passage in the top 5 | 94.1% of 598 public questions |
| Answers about a made-up company | 38 of 40 right, 2 missed, 0 wrong |
| Answers to public questions | 50 of 60 right, 8 missed, 2 marked wrong |

How each was measured, and what it doesn't show, is in [docs/RESULTS.md](docs/RESULTS.md).

One surprise: a vector index looks like the obvious choice for this, but it returned nothing at all when the question was about files the person couldn't open. The numbers, and what I did instead, are in [Why there is no vector index](docs/ARCHITECTURE.md#why-there-is-no-vector-index).

## Run it

Needs Docker, Node 22, [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com). Without Ollama, questions still return the passages, just not a written answer.

```bash
cp .env.example .env      # set both passwords, and put them in the two database addresses
docker compose up -d --wait db
uv run --env-file .env python -m clearance_search.migrate
uv run --env-file .env python -m clearance_search.model            # downloads the embedding model, 133 MB
ollama pull qwen3.5:4b                                              # writes the answers, 3.3 GB
uv run --env-file .env python -m clearance_search.auth you@example.com
(cd web && npm ci --ignore-scripts && npm run build)
uv run --env-file .env uvicorn --factory clearance_search.web:from_env
```

Then open http://localhost:8000. Use `localhost`, not `127.0.0.1`: the sign-in cookie needs https or localhost.

## Run the tests

With the database running as above:

```bash
uv run --env-file .env pytest
cd web && npm test
```

The tests make their own database and drop it afterwards. The first run downloads the embedding model (133 MB) into `models/`.

## License

MIT
