# Contributing

## Local setup

Each service is an independent Python project.

```bash
cd <service-name>
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --port <8001|8002|8003>
```

Or run everything together:

```bash
cp .env.example .env
docker compose up --build
```

## Running tests

```bash
cd <service-name>
pytest -v
```

CI runs the full test suite for all three services on every push and PR,
followed by a Docker build and an end-to-end smoke test of the whole stack.

## Code style

- Keep each service independently deployable — no shared code imports across
  service directories. Shared concerns (like JWT validation) are duplicated
  intentionally rather than pulled into a shared library, so each service
  can be deployed and scaled independently.
- New endpoints that touch ticket data must filter by `tenant_id` from the
  authenticated user's JWT — never trust a tenant ID from the request body.
- Add a test for any new endpoint, including at least one failure-path test
  (bad auth, wrong tenant, invalid input).

## Commit messages

Use conventional commits where practical: `feat:`, `fix:`, `docs:`, `test:`,
`chore:`.
