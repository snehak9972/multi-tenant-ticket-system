# Multi-Tenant Ticket Management System

A microservices-based ticketing platform (Jira-lite) built to demonstrate
production-relevant backend engineering: REST APIs, service-to-service
communication, SQL data modeling, JWT auth, multi-tenancy, containerization,
and automated testing.

## Architecture

```
                       ┌─────────────────┐
                       │   Client / UI    │
                       └────────┬─────────┘
                                │
                 ┌──────────────┼──────────────┐
                 ▼              ▼              ▼
        ┌────────────────┐ ┌───────────┐ ┌─────────────────────┐
        │  auth-service   │ │  ticket-  │ │ notification-service │
        │   (port 8001)   │ │  service  │ │      (port 8003)     │
        │                 │ │(port 8002)│ │                       │
        │ - tenants       │ │           │ │ - receives events     │
        │ - users         │ │ - tickets │ │ - logs / "delivers"   │
        │ - JWT + refresh │ │ - CRUD    │ │   notifications        │
        │ - rate limited  │ │ - comments│ │                       │
        │                 │ │ - search  │ │                       │
        │                 │ │ - stats   │ │                       │
        └────────┬────────┘ └─────┬─────┘ └───────────┬───────────┘
                 │                │                    │
                 ▼                ▼                    ▼
           ┌──────────┐    ┌──────────┐          ┌──────────┐
           │ auth.db  │    │tickets.db│          │notif.db  │
           └──────────┘    └──────────┘          └──────────┘

  ticket-service --(REST POST /notify)--> notification-service
```

**Why three services instead of one app:**
- `auth-service` owns identity — the only service that issues JWTs.
- `ticket-service` owns the core domain and **validates JWTs locally**
  (shared HS256 secret) instead of calling auth-service per request —
  a standard stateless-auth pattern that avoids a synchronous dependency
  on the auth path for every ticket read/write.
- `notification-service` is decoupled on purpose: ticket-service calls it
  fire-and-forget (2s timeout, failure logged not fatal) so a notification
  outage never blocks ticket operations. In a real deployment this call
  would be replaced by a message queue (Kafka/RabbitMQ) for guaranteed
  delivery — noted as a scaling improvement below.

**Multi-tenancy model:** row-level isolation. Every ticket/comment row
carries a `tenant_id`, every query is filtered by the `tenant_id` embedded
in the caller's JWT, and there is a composite index on `(tenant_id, status)`
since that's the most common query shape (a tenant's open tickets).

## Feature set

- **Auth:** tenant + user registration, login, JWT access tokens, **refresh
  token rotation** (old token is revoked the moment a new one is issued),
  **logout** (explicit refresh-token revocation), **rate limiting** on
  register/login/refresh to blunt brute-force and credential-stuffing.
- **Tickets:** CRUD, status/priority filtering, **full-text-ish search**
  (title + description), pagination **with total-count metadata** so a
  client can render page numbers, a stats endpoint (GROUP BY status).
- **Comments:** threaded comments per ticket, tenant-isolated like
  everything else.
- **Notifications:** event-driven, decoupled, queryable per-tenant feed.
- **Observability:** structured request logging on every service
  (method/path/status), DB-aware `/health` endpoints (not just "process is
  up" — actually pings the database).
- **Ops:** Docker healthchecks, `depends_on: condition: service_healthy`
  so ticket-service doesn't start accepting traffic before its
  dependencies are actually ready, non-root Docker users, CI pipeline
  (test → build → full-stack smoke test) on every push.

## Tech stack

| Concern              | Choice                                   |
|-----------------------|-------------------------------------------|
| Language               | Python 3.12                              |
| API framework           | FastAPI                                  |
| ORM / SQL               | SQLAlchemy 2.0 (SQLite by default, swap `DATABASE_URL` for Postgres in prod) |
| Auth                     | JWT (HS256) + rotating refresh tokens, bcrypt password hashing |
| Rate limiting            | slowapi                                  |
| Inter-service calls      | REST over HTTP (httpx)                   |
| Containerization         | Docker (non-root users, healthchecks) + docker-compose |
| CI                       | GitHub Actions (matrix test + Docker build + smoke test) |
| Testing                  | pytest + FastAPI TestClient (21 tests)   |

## Demo frontend & API testing

- **Frontend** (`frontend/index.html`) — a no-build-step HTML/JS UI to
  demo the whole system in a browser: register/login, create and filter
  tickets, view details, comment, change status. See
  `frontend/README.md` for how to run it. CORS is enabled on all three
  services specifically to support this (see `CORS_ORIGINS` below).
- **Postman collection** (`postman/TicketSystem.postman_collection.json`)
  — every endpoint across all three services, pre-wired with scripts
  that auto-capture `access_token`, `refresh_token`, and `ticket_id`
  into collection variables so you can just click through requests
  top-to-bottom after running "Register" once.

## Running locally

### Option A — Docker Compose (recommended)
```bash
cp .env.example .env    # override JWT_SECRET before any real deployment
docker-compose up --build
```
- auth-service:         http://localhost:8001
- ticket-service:       http://localhost:8002
- notification-service: http://localhost:8003

Interactive API docs (Swagger UI) are auto-generated by FastAPI at
`/docs` on each service, e.g. http://localhost:8001/docs.

### Option B — run each service directly
```bash
# terminal 1
cd auth-service && pip install -r requirements.txt
uvicorn main:app --port 8001

# terminal 2
cd notification-service && pip install -r requirements.txt
uvicorn main:app --port 8003

# terminal 3
cd ticket-service && pip install -r requirements.txt
NOTIFICATION_URL=http://localhost:8003 uvicorn main:app --port 8002
```

All three services must share the same `JWT_SECRET` env var (defaults to
a dev value — **override this in any real deployment**, see `.env.example`).
`CORS_ORIGINS` (default `*`) controls which browser origins may call the
APIs directly — tighten this to your real frontend's origin before
deploying publicly.

## Example flow (curl)

```bash
# 1. Register a user (creates the tenant "acme-corp" if it doesn't exist)
curl -X POST localhost:8001/register -H "Content-Type: application/json" \
  -d '{"tenant_name":"acme-corp","email":"admin@acme.com","password":"secret123","role":"admin"}'
# → { "access_token": "...", "refresh_token": "...", "tenant_id": 1, "role": "admin" }

# 2. Create a ticket
curl -X POST localhost:8002/tickets -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"title":"Login page 500 error","priority":"critical","assignee_email":"dev@acme.com"}'

# 3. Update its status — this fires a notification behind the scenes
curl -X PATCH localhost:8002/tickets/1 -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" -d '{"status":"in_progress"}'

# 4. Add a comment
curl -X POST localhost:8002/tickets/1/comments -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" -d '{"body":"Reproduced locally, investigating."}'

# 5. Search tickets
curl "localhost:8002/tickets?search=login" -H "Authorization: Bearer <TOKEN>"

# 6. Refresh an expiring access token (rotates the refresh token too)
curl -X POST localhost:8001/refresh -H "Content-Type: application/json" \
  -d '{"refresh_token":"<REFRESH_TOKEN>"}'

# 7. Log out (revokes the refresh token server-side)
curl -X POST localhost:8001/logout -H "Content-Type: application/json" \
  -d '{"refresh_token":"<REFRESH_TOKEN>"}'
```

## API summary

**auth-service**
| Method | Path        | Description                          |
|--------|-------------|---------------------------------------|
| POST   | `/tenants`  | Create a tenant explicitly            |
| POST   | `/register` | Register a user (creates tenant if new), returns access + refresh token |
| POST   | `/login`    | Log in, returns access + refresh token |
| POST   | `/refresh`  | Exchange a refresh token for a new access + refresh token pair (rotates) |
| POST   | `/logout`   | Revoke a refresh token                |
| GET    | `/health`   | Liveness + DB connectivity check      |

**ticket-service** (all require `Authorization: Bearer <token>`)
| Method | Path                          | Description                        |
|--------|-------------------------------|--------------------------------------|
| POST   | `/tickets`                    | Create a ticket                     |
| GET    | `/tickets`                    | List tickets — filter by status/priority/search, paginated with total count |
| GET    | `/tickets/{id}`                | Get one ticket                      |
| PATCH  | `/tickets/{id}`                | Update a ticket (partial)           |
| DELETE | `/tickets/{id}`                | Delete a ticket                     |
| GET    | `/tickets/stats/summary`       | Count of tickets grouped by status  |
| POST   | `/tickets/{id}/comments`       | Add a comment                       |
| GET    | `/tickets/{id}/comments`       | List a ticket's comments            |
| GET    | `/health`                      | Liveness + DB connectivity check    |

**notification-service**
| Method | Path             | Description                              |
|--------|------------------|--------------------------------------------|
| POST   | `/notify`        | Internal — called by ticket-service on events |
| GET    | `/notifications` | List recent notifications for a tenant    |
| GET    | `/health`         | Liveness + DB connectivity check          |

## Testing

Each service has its own test suite (21 tests total), covering the
happy path, validation errors, auth failures, refresh-token rotation,
comment scoping, search, and — most importantly — **tenant isolation**
(a tenant can never read or modify another tenant's tickets or comments):

```bash
cd auth-service && python3 -m pytest -q
cd ticket-service && python3 -m pytest -q
cd notification-service && python3 -m pytest -q
```

CI (`.github/workflows/ci.yml`) runs this automatically on every push/PR,
then builds all three Docker images, then boots the full stack via
docker-compose and runs a live end-to-end smoke test against it.

## Is this "industry ready"?

For a portfolio/trainee-analyst project, yes — it demonstrates the full
list of required skills (Java-equivalent OOP via Python classes, DSA in
the search/pagination logic, SQL schema design with indexes and
constraints, REST APIs, microservices, Git-ready structure, containerized
deployment, and cloud-portable config). It is **not** a finished
production system — see below for what's still missing before it would
actually run a real company's support desk.

## What I'd still add for a real production deployment

- Replace the synchronous REST call to notification-service with a
  message queue (Kafka/RabbitMQ) for guaranteed, retryable delivery.
- Swap SQLite for Postgres in all three services (`DATABASE_URL` env var
  already makes this a one-line change).
- Real email/SMS/Slack delivery in notification-service (currently
  logs the message instead of sending it).
- Centralized structured logging / tracing across services (e.g. an
  OpenTelemetry collector) so a single request can be traced across
  auth → ticket → notification.
- Admin-only endpoints (e.g. only `role=admin` can delete tickets or
  manage other users) — role is already on the JWT, just not enforced
  everywhere yet.
- API gateway in front of the three services instead of exposing each
  port directly.
