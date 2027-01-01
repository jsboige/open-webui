# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a **fork/clone of Open WebUI** (v0.11.0) — an extensible, self-hosted AI chat platform. This instance runs **multiple tenant deployments** via per-tenant docker-compose and env files.

**Stack**: SvelteKit 2 + Svelte 5 (frontend) / FastAPI 0.136 + SQLAlchemy 2 (backend) / Python 3.11+

> **Deployment details** (infrastructure, tenants, services, machine fleet, maintenance roadmap) are in `.claude/DEPLOYMENT.md` (not committed — local only).

## Development Commands

### Frontend (SvelteKit + Vite)
```bash
npm run dev              # Dev server with HMR (runs pyodide:fetch first)
npm run build            # Production build
npm run lint:frontend    # ESLint with --fix
npm run lint:types       # svelte-check type validation
npm run format           # Prettier formatting
npm run test:frontend    # Vitest tests
npm run i18n:parse       # Extract i18n translation keys
```

### Backend (FastAPI + Uvicorn)
```bash
open-webui serve         # Production server on port 8080
open-webui dev           # Dev server with auto-reload
bash backend/start.sh    # Docker entrypoint (configurable workers)
```

### Combined Lint
```bash
npm run lint             # Runs lint:frontend + lint:types + lint:backend (pylint)
```

### Docker (default compose, includes Ollama)
```bash
make install             # docker compose up -d
make startAndBuild       # docker compose up -d --build
make stop                # docker compose stop
make update              # git pull + rebuild + restart
```

### Testing
- **Frontend**: `npm run test:frontend` (Vitest)
- **E2E**: Cypress (`cypress/` directory)
- **Backend**: `pytest` (optional deps in pyproject.toml `[project.optional-dependencies]`)

## Architecture

### Backend (`backend/open_webui/`)
- **`main.py`** — FastAPI app init, all middleware (CORS, sessions, compression, audit), mounts all routers and socket.io
- **`env.py`** — All environment variable loading (extensive, 400+ lines). Loads `.env` from repo root
- **`routers/`** — One file per domain: `ollama.py` and `openai.py` proxy LLM APIs; `retrieval.py` handles RAG (largest router); `auths.py` for JWT/LDAP/OAuth
- **`models/`** — SQLAlchemy 2 models. Each file typically defines a `Model`, `Form` classes, and a `ModelTable` class with CRUD methods
- **`internal/db.py`** — Database engine setup (SQLite default, PostgreSQL supported). Uses both SQLAlchemy and Peewee (legacy migrations via peewee-migrate, new migrations via Alembic)
- **`socket/main.py`** — Socket.IO for real-time chat streaming, user presence, model status broadcasting
- **`storage/provider.py`** — Pluggable storage abstraction (local, S3, Azure Blob, GCS)
- **`retrieval/`** — RAG components: embedding, reranking, vector DB clients (ChromaDB, Qdrant, Elasticsearch, Pinecone, PGVector, etc.)

### Frontend (`src/`)
- **`routes/(app)/`** — Main app (auth-protected): chat (`c/[id]`), admin panel, workspace (models/prompts/tools/knowledge/functions), channels, notes
- **`routes/auth/`** — Login/signup page
- **`lib/apis/`** — Typed API client wrappers matching backend routers
- **`lib/components/`** — Reusable Svelte components (chat, admin, workspace, common)
- **`lib/stores/`** — Svelte stores for global state management
- **`lib/i18n/`** — i18next translations (many locales)
- **`lib/utils/`** — Shared utility functions

### Key Patterns
- **Auth**: JWT tokens via `PyJWT` (`utils/auth.py` imports `jwt`; `python-jose` was dropped upstream — `joserfc` remains for JWKS/OIDC), RBAC with user groups. Multiple backends (local, LDAP, OAuth, SAML, SCIM 2.0)
- **Real-time**: python-socketio for streaming chat responses and presence
- **Sessions**: StarSessions with optional Redis backend for horizontal scaling
- **Config**: Most settings stored in database and configurable at runtime via admin UI. Environment variables in `env.py` serve as defaults/overrides
- **Migrations**: Dual system — Peewee-migrate (legacy `backend/open_webui/migrations/`) and Alembic. Run automatically on startup if `ENABLE_DB_MIGRATIONS=true`

## Key Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | SQLAlchemy connection string | `sqlite:///...webui.db` |
| `VECTOR_DB` | Vector DB backend | `chroma` |
| `QDRANT_URI` | Qdrant server URL | — |
| `WEBSOCKET_REDIS_URL` | Redis for WebSocket pub/sub | — |
| `WEBSOCKET_REDIS_LOCK_TIMEOUT` | Redis lock TTL (seconds) | `60` |
| `WEBUI_SECRET_KEY` | JWT/session secret | auto-generated |
| `ENABLE_OLLAMA_API` | Ollama feature toggle | `true` |
| `AIOHTTP_CLIENT_TIMEOUT` | HTTP client timeout | `300` |
| `STORAGE_TYPE` | File storage (`local`, `s3`, etc.) | `local` |

## Git & Remotes

- `origin` → `jsboige/open-webui` (fork, pour pousser)
- `upstream` → `open-webui/open-webui` (officiel, pour tirer les mises à jour)
- **Working branch = `main`** (décision user du 04/12/2026, « MAJ main ») : `main` a été fusionnée avec `dev` (PR #17, merge `70404b26d`, arbre identique à `dev`), le checkout principal est sur `main`, et `dev` reste figée à `95a5925cd` en instantané. Avant cette date, la lane travaillait sur `dev` et `main` était restée à v0.8.10.
- Sync upstream (depuis `main`) : `git fetch upstream --tags`, branche `sync/upstream-dev-<date>` depuis `main`, `git merge --no-ff --no-commit upstream/dev`, commit de merge, push, PR vers `main`, puis fast-forward de `main`. **Jamais de rebase** : le commit de merge reste dans la chaîne de premier parent (forme des syncs du 14/09, 05/10, 29/10, 08/11, 03/12).

## Deployment Scripts

| Script | Purpose |
|--------|---------|
| `scripts/preflight-cleanup.py` | Delete broken functions, clean model filterIds, purge spam, delete old KBs |
| `scripts/purge-pending-bots.py` | Classify and purge automated `pending` signups across the 7 tenants: `plan` writes a read-only export (public fields only), `apply --yes` deletes only accounts still `pending` and classed `bot` — a plausible student is kept and listed |
| `scripts/configure-tenant.py` | Clone all config sections from myia to tenants via API (6 sections: OpenAI, Embedding, Audio, Image, RAG, Tool Servers) |
| `scripts/shallow-copy-kbs.py` | Copy KB metadata between PostgreSQL databases (same UUIDs = shared Qdrant vectors) |
| `scripts/install-community-functions.py` | Install/update community functions and tools (8 total) |
| `scripts/migrate-sqlite-to-postgres.py` | SQLite→PG migration (runs inside container, SAVEPOINT-based error handling) |
| `scripts/bulk-kb-upload.py` | Host-side PDF uploader with skip-existing, delay, size filtering |
| `scripts/create-thematic-kbs.py` | Create thematic KBs from Bibliographie IA subdirectories |
| `scripts/checklist-tenant-verification.md` | Pre-course/deployment checklist for tenant instances |

## Notes — operational rules (detail: `docs/deployment-history.md`)

- `.env` files at root (`myia.env`, `epf.env`, …) contain secrets — never commit them. `.gitignore` blocks `*.env` and allows `*.env.example`; `tenant.env.example` is the template for a new tenant.
- Dockerfile: multi-stage Node.js → Python 3.11 slim, port 8080 internal; build args `USE_CUDA`, `USE_OLLAMA`, `USE_SLIM`. Compose `--env-file` only interpolates into the compose file — variables must also be in `environment:` to reach the container. Tika image has wget, NOT curl. Volumes are prefixed with the project name (`external: true` + `name:` to keep them when renaming a project).
- Boot-testing an image with `docker run` and no config looks hung (default `RAG_EMBEDDING_ENGINE` empty ⇒ downloads `all-MiniLM-L6-v2` from HuggingFace). Pass `-e RAG_EMBEDDING_ENGINE=openai`; `/health` then answers in ~20 s.
- **`docker logs --since` can silently return nothing on a healthy container** (torn json-file line halts the forward parser; `--tail` still works). Detect with `python scripts/docker-log-health.py`; scan with `--tail`, never `--since`; only `up -d --force-recreate` starts a new file.
- **`grep 502` matches the milliseconds of the timestamp**, not the HTTP status — anchor on the status field (`" 5[0-9][0-9] "`).
- **A `Local.*` model missing from `/api/models` (404 `Model '' was not found`) is a PATH problem.** Since 2026-12-06 the medium connector (`prefix_id: "Local"`) points to the LAN `http://192.168.0.47:5002/v1` on all 7 tenants (DHCP lease — if ai-01's address changes, the 7 connectors break and the public name is the fallback). OWUI's model-list timeout is 10 s and `MODELS_CACHE_TTL` is 1 s; a longer public `/v1/models` empties the cache. Run a two-endpoint A/B (LAN vs public, queue drained AND active) before concluding.
- **Never print a container's `Env` or `Cmd`.** Read names only (`| cut -d= -f1`), then a value only for an explicitly named non-secret variable; fingerprint a secret as length + `sha256:8hex`. Backticks inside **double** quotes are command substitution — pass `gh` bodies via `--input file.json`.
- **Under v0.14.x a base-model override row must carry `base_model_id = NULL`** (same `id` as the base model). A legacy self-pointing row (`base_model_id == id`) still answers for admins but makes every wrapper over it return `Model not found` to non-admins — this silently broke the five `tp-*` tutors, the three expert wrappers and `Local.qwen3.6-35b-a3b-fast` fleet-wide from the v0.14.3 rollout (2026-12-23) and was only found on 2026-12-31: **admin-only probes are blind to it, keep one non-admin probe** (service account in `service-accounts.env`). Fix shape, rollback line and proof: `docs/deployment-history.md` (2026-12-31 entry).
- **Never create an admin API key on a tenant** — admin access is the sign-in with the root `.env` credentials. The one that existed was revoked on 2026-12-31 after a security incident; v0.14.3 holds **one key per user**, `POST /api/v1/auths/api_key` answers in the `api_key` field and shows the key once — write it to disk before any further call. Connection flags live in `openai.api_configs` (a **dict** keyed by connection index: `enable`, `prefix_id`, `model_ids`); a disabled connection is not polled, so a dead endpoint behind `enable: false` costs nothing.
- **The `api.mini`, `api.micro` and `api.large` connections are disabled on all 7 tenants and serve no model** (measured 2027-01-01: same layout and same keys on every site). Not an incident and nothing to repair: do not re-enable one, and do not replace its key before the engine owner hands over the new value. Read `enable` in `openai.api_configs` before calling a `Local.*` model "missing".
- **Masking local traces: feed `redact-local-traces.py` every env file** (the root `.env` and the seven `<tenant>.env`). A pass fed one file leaves the other tenants' admin passwords, `WEBUI_SECRET_KEY`s and bot passwords in clear — a second pass on 2027-01-01 found 79 more occurrences after a first one had masked 41. Its « valeur trop courte (< 8) » note can also apply to a *derived form* (an unquoted value containing `#` is offered whole and cut before the `#`): the whole value is still masked — measure the length before concluding that a secret is weak.
- **The session shell carries secret-named variables** (measured 2026-12-15: `QDRANT_API_KEY` — a live key —, `QDRANT_URL`, `EMBEDDING_API_KEY`, `MCP_BEARER_TOKEN`; origin not established, none of them in the `env` block of `~/.claude/settings.json`). `docker compose config`, `env` and `printenv` render them, and Compose lets the shell override `--env-file` ⇒ render to a file read through a filter that prints names or statuses only, and prefix a compose file's own variables (`SANDBOX_*` in `docker-compose-sandbox.yaml`).
- Fork release workflows (`release.yml`, `release-pypi.yml`, `docker.yaml`) are `disabled_manually` (#24); the `ghcr.io/jsboige/open-webui` images remain (token without `delete:packages`). A `v0.13.x` tag on the fork is never the upstream commit. `gh` here is logged in as `jsboigeEpita`: use `GH_TOKEN=$(gh auth token --user jsboige) gh …`, never switch the shared account.
- **Current state: 7/7 tenants on official `v0.14.3`** (deployed 2026-12-23, 6 migrations, Alembic head `a8c3e5f2d917`) ⇒ **rollback = PG restore** (`backups/owui-daily-v0143/2026-12-23/`) then pin `v0.14.0` — **the `v0.14.0`, `v0.13.5` and `v0.13.4` images must never be pruned**. Only `v0.14.3`, `v0.14.0`, `v0.13.5` and `v0.13.4` are kept locally. The fork's source is not synced to `v0.14.3` (880 commits of the tag missing from `main`).
- **Channel bots (`scripts/bots/channel_bot.py`) renew their access token since 2026-12-23 (PR #36).** v0.14.3 issues 15-minute tokens (`ACCESS_TOKEN_MAX_AGE`) and disconnects a socket whose token has expired (revalidation every 30 s); a `user-join` answered `None` is an anonymous socket in no channel room. The client reads the JWT `exp`, signs in again 120 s before expiry, signs in again after a refused join and retries a failed initial sign-in, so a healthy bot logs `Logged in as … token expires in` then `Joined as: {'id'…}` about every 13 minutes: **prove it with `python -I .tmp/bot_renewal_check.py`** (last authenticated join < 20 min old, 7/7) — one `Joined as` line, whatever its shape, is not a liveness proof. `.tmp/rollout_tenant.py` still restarts the tenant's bot after a rollout and exits 3 without a fresh authenticated join (a guard; the patched client is designed to recover by itself). The 7 images carry the fix since 14:15Z; `<tenant>-open-webui-channel-bot:pre-refresh` = the one-sign-in client, kept for rollback. Offline tests: `scripts/bots/test_channel_bot_tokens.py`, run inside the bot image. **Since 2026-12-24 00:21Z the `myia` bot runs on the Docker internal network** (Q23 pilot): `CHANNEL_BOT_WEBUI_URL=http://myia-open-webui-open-webui-1:8080` in `myia.env` (never committed), the OWUI server sees its sign-in from the Docker network while the other six bots still use the public name; roll back with `python -I .tmp/tir274_bot_internal_pilot.py --tenant myia --rollback`.
- **The STT adapter is a lane-built image, not an official one**, and one container (`myia-open-webui-whisper-stt-adapter-1`) serves the dictation of the 7 tenants. It carries the PR #30/#31 fix (`max_new_tokens = None`) since 2026-12-23 13:13Z; rollback = tag `:pre-pr30`. Prove STT with **real speech on one tenant** — silence is a false green. Detail: `docs/deployment-history.md`.
- **Version upgrades run under the maintainer's standing signoff (decision 2026-12-15)**: prepare (fresh backup, esg pilot, written rollback), announce, execute — no « GO ? » per upgrade; escalate only on trouble. **Since 2026-12-23 (maintainer's answers relayed by `myia-ai-01:CoursIA`)**: the disk door is no longer a percentage (Maintenance#664: 100 GB free on the volume = work permitted), short targeted service interruptions need no prior accord once announced ahead and mitigated between lanes (only a definitive stop of a service does), and the lane merges its own PRs (Q21 = (b)). The signoff covers no other change. It also asks for a regular resync of the forks. Procedure and per-release records: `docs/deployment-history.md`.
- CI of the fork: green since 2026-12-05 (#16) except Ruff on 4 upstream files; `npm run i18n:parse` is destructive (`keepRemoved: true` through `i18next-parser.fork.config.ts`); local Node is v24 + `engine-strict` ⇒ `npm ci --force --engine-strict=false`; `lint:types` is non-gated — validate against its baseline. Details and per-release deltas: `docs/deployment-history.md`.
