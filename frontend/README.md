# Demo Frontend

A single-file, no-build-step HTML/JS UI for demoing the ticket system —
register/login, create tickets, filter/search, view details, comment, and
change status, all against the live backend.

## Running it

1. Start the backend (either `docker-compose up --build` from the repo root,
   or run the three services directly — see the main README).
2. Open `frontend/index.html` directly in a browser, or serve it:
   ```bash
   cd frontend && python3 -m http.server 5500
   ```
   then visit `http://localhost:5500`.
3. The top of the page shows live health dots for all three services. If a
   service isn't reachable at the default `localhost:800x` URLs, edit the
   endpoint fields in the "Backend endpoints" card.
4. Register a tenant + admin user, then create and manage tickets.

## Notes

- This is a demo/reference UI, not a production frontend — no build tooling,
  no framework, plain `fetch()` calls straight to the three services.
- CORS is enabled on all three services (`allow_origins=*` by default, see
  `CORS_ORIGINS` env var) specifically so this can run as a static file
  without a proxy in front of it. **Lock `CORS_ORIGINS` down to your real
  frontend's origin before deploying anywhere public.**
- Tokens are kept in memory only (a JS variable) — refreshing the page logs
  you out. That's intentional for a demo; a real frontend would use secure,
  httpOnly cookies or a proper token-storage strategy.
