# Q1SSL Project Tracker (self-hosted)

- `backend/` — FastAPI + PostgreSQL: sign-in, REST API, live updates (`/api/stream`), change history, and the
  Claude connector (MCP) at `/c/<TRACKER_MCP_TOKEN>/mcp`.
- `frontend/index.html` — the tracker website (served by the backend).
- `deploy/` — systemd unit and nginx config. Steps are in `DEPLOY.md`.

Run locally for testing:
```bash
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cat > .env <<'X'
TRACKER_ENV=dev
TRACKER_DATABASE_URL=sqlite:///./dev.db
TRACKER_SECRET_KEY=dev-only-secret-key-change-me-0123456789
TRACKER_MCP_TOKEN=dev-only-mcp-token-change-me-0123456789
TRACKER_COOKIE_SECURE=false
TRACKER_PUBLIC_URL=http://127.0.0.1:8030
X
.venv/bin/python -m app.cli create-user --email you@q1ssl.com --name You --role admin
.venv/bin/uvicorn app.main:app --port 8030
```
