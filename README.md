# VidYour

Requires Python 3.14 with [uv](https://docs.astral.sh/uv/) (`brew install uv`), Node 20+, and FFmpeg on `PATH`.

Copy `.env.example` to `.env` at the repository root and fill in whichever providers you use; everything falls back to local providers when empty.

## Backend

```sh
cd backend
uv sync --frozen --extra dev
DATA_DIR=../data .venv/bin/uvicorn --factory app.main:create_app --port 8000
```

## Frontend

```sh
cd frontend
npm install
npm run dev   # http://localhost:5173, proxies /api to :8000
```

## End-to-end tests

```sh
cd frontend
npm run test:e2e   # ~1 min; real backend, Vite, Chromium and FFmpeg
```

The suite starts its own backend and Vite on throwaway data, generates its test media with FFmpeg, and costs nothing to run: it forces `AI_PROVIDER=local`, blanks every API key, AWS credential and S3 setting from `.env`, and points outbound traffic at a dead proxy. It refuses to start if any paid setting would still reach the backend. Set `E2E_BACKEND_PORT` / `E2E_FRONTEND_PORT` to run two copies at once.
