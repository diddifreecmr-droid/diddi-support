# Architecture — diddi-support

> Inside view of this module. Read this before touching code.
> Last checked against code: 2026-12-12 (ticket 207). Anything not checked is marked "not verified".

## 1. Purpose
DiddiSupport is the shared customer-support foundation of DiddiFree. It owns support cases, case messages, attachment references, SOS alert state, support actions (a request to cancel a ride or refund a payment), the audit trail and the outbox of support events.
It does NOT own rides, orders, deliveries, identities, file bytes or payment execution (`manifests/diddi-support.v1.json`, `ownership.does_not_own`). It reads a small "business context" from the owner module when an agent needs it.
It has no end-user API and no WebSocket. The mobile app talks to DiddiComms (`/comms/v1/support/*`), which calls this service over S2S. This is what "hosted in DiddiComms for the MVP" means in practice (`runtime.current_host` in the manifest); the code here still runs as its own container on port 8050.

## 2. Stack
- Language: Python >= 3.11 (`pyproject.toml`).
- Framework: FastAPI + uvicorn, one small app (`src/diddi_support/main.py`).
- Database: PostgreSQL 16 (`postgres:16-alpine` in `docker-compose.yml`), SQLAlchemy 2 async + asyncpg.
- Migrations: plain numbered SQL files run by a home-made runner (`src/diddi_support/ops/migrate.py`). No Alembic.
- Redis 7: only as the target of the outbox (Redis Stream). The API process itself never opens a Redis connection.
- HTTP client: httpx. JWT: PyJWT (RS256 through JWKS only; no local HS256 mode).
- Settings: pydantic-settings (`src/diddi_support/core/config.py`).
- Metrics: prometheus-client. Worker: port 9105, no auth, private Docker network only (never published on the host). API: `GET /metrics`, bearer `METRICS_BEARER_TOKEN` (empty = 404), counters by route template (`core/observability/metrics.py`).
- Tooling: pip + setuptools (no lock file), ruff, pytest + pytest-asyncio.

## 3. Layout
| Path | What lives there |
|---|---|
| `src/diddi_support/main.py` | App creation, manifest load at import, router mounts, `/health/live`, `/health/ready`, `/support/v1/ping`, 401 handler. |
| `src/diddi_support/core/` | `config.py` (all settings), `auth.py` (service and agent JWT checks), `database.py` (engine, optional session), `manifest.py` (manifest schema and loader). |
| `src/diddi_support/domain/` | Pure rules: `cases.py` (case, statuses, transitions, in-memory repository and service), `messages.py`, `sos.py`, `actions.py`, `handoff.py`, `events.py` (event type names). |
| `src/diddi_support/application/` | Thin services. Each file has an in-memory service and a `Persistent*` service that wraps the Postgres repository. `context.py` holds the `BusinessContext` contract and `ContextService`. |
| `src/diddi_support/infrastructure/persistence/` | `models.py` (9 SQLAlchemy tables), `repository.py` (`PostgresSupportCaseRepository`: every write, with audit + outbox rows in the same transaction). |
| `src/diddi_support/infrastructure/context/http.py` | HTTP client that reads business context from owner modules; builds providers from settings. |
| `src/diddi_support/infrastructure/files/client.py` | HTTP client for DiddiFiles temporary access. |
| `src/diddi_support/infrastructure/outbox.py` | Outbox dispatcher, event envelope, Redis Stream publisher, metrics. |
| `src/diddi_support/ops/` | Entry points: `migrate.py` (migrations), `outbox_worker.py` (worker loop). |
| `src/diddi_support/presentation/internal_router.py` | ALL routes (1247 lines): S2S router `/support/v1/internal` and agent router `/support/v1/backoffice`, plus request/response schemas. |
| `migrations/` | 10 SQL files, `0001` to `0010`. |
| `manifests/diddi-support.v1.json` | Module manifest (`diddi.module.v1`): scopes, routes, events, ownership. Loaded at startup. |
| `docs/` | French docs: `api/` (generated `openapi.json`, error catalog), `integrations/`, `realtime/outbox-events.md`, `reference/`, `guides/`, `changelog/`. |
| `env/` | Env var templates per environment (names only, no secrets). |
| `deploy/observability/prometheus/support-alerts.yml` | Alert rules for the outbox metrics. |
| `scripts/generate_openapi.py` | Writes `docs/api/openapi.json` from the app. |
| `tests/` | 15 test files. They run without Postgres or Redis. |
| `Dockerfile`, `docker-compose.yml` | Build and the deployed stack (5 services). |
| `DIDDI_MODULE_PROTOCOL_V1.md`, `SPRINT_PLAN_DIDDI_SUPPORT_MVP.md` | Protocol text and sprint plan (not read in full). |

## 4. Layers and rules
`presentation` → `application` → `domain` ← `infrastructure`. The graph reports no import cycles (`graphify-out/GRAPH_REPORT.md`).
- **Two storage modes in every route.** `get_session_optional` (`core/database.py`) yields `None` when `DATABASE_URL` is empty. Each handler then uses module-level in-memory services created at import in `internal_router.py`. With a database it uses the `Persistent*` services. New routes must handle both branches, or tests break.
- **Auth is a FastAPI dependency.** S2S routes use `require_support_service` (or the wrappers `require_context_reader`, `require_diddicomms`). Agent routes use `require_support_agent`. Scope and permission strings are then checked inside each handler.
- **Writes go through `PostgresSupportCaseRepository`.** Each write adds the business row, a `support_audit_events` row and a `support_outbox_events` row, then commits once.
- **Errors.** Handlers raise `HTTPException(status, detail={"code": "..."})`. Auth failures raise `ServiceAuthenticationError`, turned into 401 with the same body shape in `main.py`. Codes are listed in `docs/api/error-catalog.md` (completeness not verified).
- The layering is loose in places: `application/*.py` imports the Postgres repository directly, and `infrastructure/context/http.py` imports from `application/context.py`.
- **The rules are now checked (ticket 156, standard section 9).** `pyproject.toml` (ruff: banned imports `TID251`, `C901` max 15, `E722`, `T20`, `ERA001`, `F401`; existing `select` kept) and `tests/test_architecture.py` (static, no Postgres/Redis: domain imports no framework/DB/settings, application does not import infrastructure/presentation, settings read only by `core`/`infrastructure`/`presentation`/`ops`/`main.py`, no file over 800 lines). Today's violations are listed in `tests/architecture_baseline.txt` (4 application files, 2 large files) and in the `per-file-ignores` baseline of `pyproject.toml`. A new violation fails; a fixed one must be removed from the lists.

## 5. Main flows
1. **Create a case** — `POST /support/v1/internal/cases`: `create_case` in `presentation/internal_router.py` → checks scope `diddi-support:cases:create`, caller/origin rule, `Idempotency-Key` → `PersistentSupportCaseService.open_case` (`application/cases.py`) → `PostgresSupportCaseRepository.create_or_get` (`infrastructure/persistence/repository.py`): reserves the key in `support_case_operations`, inserts the case, audit and outbox (`support.case.created.v1`) in one transaction. Same key + same body returns the same case; same key + different body returns 409 `IDEMPOTENCY_CONFLICT`.
2. **User or AI message from DiddiComms** — `POST /support/v1/internal/cases/{case_id}/messages`: `create_user_message` → only `service:diddicomms`, scope `diddi-support:messages:write` → author rules (user must be the case reporter; AI author id must be `service:diddicomms`) → `create_or_get_message` → message + audit + outbox `support.case.message.created.v1`.
3. **Agent works a case** — `/support/v1/backoffice/cases/*`: list, `assign`/`transfer`, `transition`, `messages`, `attachments`, `timeline`. Status moves follow `ALLOWED_TRANSITIONS` in `domain/cases.py`; a bad move raises `InvalidCaseTransition`. `save_update` in the repository emits `support.case.assigned.v1`, `support.case.updated.v1` or `support.case.resolved.v1`.
4. **Business context** — `GET /support/v1/internal/context/{origin_service}/{resource_type}/{resource_id}` or `.../cases/{case_id}/context` (also the backoffice twin) → `ContextService.get_context` (`application/context.py`) → `HttpContextProvider.fetch` (`infrastructure/context/http.py`) calls the owner at `/internal/v1/support/{resource_type}/{resource_id}/context` → response validated as `BusinessContext` (`diddi.context.v1`, extra fields forbidden) → audit row `support.context.read`. Nothing from the owner is stored.
5. **Outbox to Redis** — `python -m diddi_support.ops.outbox_worker` → `OutboxDispatcher.run_once` (`infrastructure/outbox.py`): claims rows with `FOR UPDATE SKIP LOCKED` and a lease, builds the envelope (`event_envelope`), trims the payload to a whitelist (`_safe_payload`), `XADD` to the stream, then sets `published_at`. Failures back off exponentially; after `OUTBOX_MAX_ATTEMPTS` the row is quarantined. A message event that is not `user_visible` is quarantined on purpose.
6. **SOS and actions** — `POST /support/v1/internal/sos` creates an alert (deduplicated by `origin_service` + `source_alert_id`); agents `confirm` → `start` → `complete` under `/support/v1/backoffice/sos/*` (`domain/sos.py`). `POST /support/v1/backoffice/actions` records an action by `operation_key`; the owner module reports the outcome with `POST /support/v1/internal/actions/{action_id}/result` (`domain/actions.py`). Support itself never calls DiddiGo or DiddiPay to execute the action.

## 6. Data
- One PostgreSQL database, owned only by this repo. No schema prefix (default `public`).
- Tables (`infrastructure/persistence/models.py`): `support_cases`, `support_case_operations` (case idempotency keys), `support_case_messages`, `support_message_operations` (message idempotency keys), `support_case_attachments` (file references only), `support_sos_alerts`, `support_actions`, `support_audit_events`, `support_outbox_events`. The runner adds `support_schema_migrations`.
- Migrations: `migrations/NNNN_name.sql`, applied in file-name order, each in one transaction, recorded by file name. Run by the `support-migrate` compose service before the API and worker start. The app never calls `create_all`.
- The SQLAlchemy models are written by hand and must match the SQL files; nothing checks this automatically (`tests/test_migrations.py` and `tests/test_repository_mapping.py` cover part of it, extent not verified).
- Redis holds only the event stream (default name `diddisupport.events`, capped by `OUTBOX_STREAM_MAXLEN`).
- Conversation mode (AI / human handoff) is kept in process memory only (`domain/handoff.py`). It is not in the database.

## 7. Run and test
From the repo root (PowerShell). Commands come from `README.md` and `docker-compose.yml`. They were not executed during this check (the ecosystem map notes this repo has no venv installed).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
uvicorn diddi_support.main:app --reload --port 8050   # in-memory mode if DATABASE_URL is empty

# Full stack: migrate job, API (8050), outbox worker (metrics 9105), Postgres, Redis (host port 16382)
docker compose up --build

# One-off pieces (need DATABASE_URL; the worker also needs REDIS_URL)
python -m diddi_support.ops.migrate
python -m diddi_support.ops.outbox_worker

# Tests and checks
python -m pytest
ruff check .
docker compose config

# Regenerate the OpenAPI file after any route or schema change
python scripts/generate_openapi.py
```
- Tests use `fastapi.testclient.TestClient` and replace auth with `app.dependency_overrides[require_support_service]` / `[require_support_agent]`. They rely on the in-memory mode, so run them with `DATABASE_URL` unset.
- The app must be started from the repo root: `MANIFEST_PATH` defaults to the relative path `manifests/diddi-support.v1.json`.
- No CI workflow exists in this repo (no `.github/` folder).

## 8. Critical zones — ask before editing (proposed — human to confirm)
| Path | Why it is critical | What breaks if changed wrongly |
|---|---|---|
| `src/diddi_support/core/auth.py` | Verifies DiddiFreeID service and agent JWTs (RS256, JWKS, issuer, audience, claims, `X-Client-ID`). `BackofficePrincipal`, `ServicePrincipal` and `require_support_service()` are graph god nodes. | Every route returns 401, or untrusted callers get in. |
| `src/diddi_support/presentation/internal_router.py` | All public paths, request/response schemas, scope and permission strings, caller/origin rules. | DiddiComms and DiddiAdmin calls fail; one service could open cases for another. |
| `src/diddi_support/infrastructure/persistence/repository.py` | `PostgresSupportCaseRepository` is the top god node (58 edges). Holds idempotency, audit and outbox writes in one transaction. | Duplicate cases or messages, lost events, missing audit. |
| `src/diddi_support/infrastructure/persistence/models.py` | Table mapping that must match the SQL migrations by hand. | Runtime SQL errors on staging only (tests do not use Postgres). |
| `migrations/`, `src/diddi_support/ops/migrate.py` | Schema history. Runs automatically before each deploy. Applied files are tracked by file name. | Editing or renaming an applied file is silently skipped or re-run; a bad file blocks the API and worker from starting. |
| `src/diddi_support/infrastructure/outbox.py`, `src/diddi_support/domain/events.py` | Event names, envelope and payload whitelist of the `diddisupport.events` stream; rule that internal notes are never published. | DiddiComms misreads or drops events; private note content leaks. |
| `src/diddi_support/application/context.py` | `BusinessContext` (`diddi.context.v1`) contract with `extra="forbid"`, implemented by DiddiGo, DiddiSend, DiddiFood. | Every context read returns 503 `CONTEXT_PROVIDER_INVALID_RESPONSE`. |
| `src/diddi_support/infrastructure/context/http.py` | Owner path, headers and client-credentials token flow. | Context reads fail for all owner modules. |
| `src/diddi_support/domain/cases.py` | `SupportCase`, `CaseStatus`, `ALLOWED_TRANSITIONS`; status strings also sit in a DB check constraint and in API/event payloads. | Case state machine; consumers that read `status`. |
| `src/diddi_support/core/config.py` | All env var names and defaults (issuer, audiences, allowed callers, stream name). | A renamed field silently drops a deployed variable. |
| `manifests/diddi-support.v1.json`, `src/diddi_support/core/manifest.py` | Loaded at import; the app does not start if it is missing or invalid. Declares the contract for other modules. | Startup failure; contract drift. |
| `Dockerfile`, `docker-compose.yml` | The Portainer stack file (per `ECOSYSTEM_MAP.md`): migrate → API + worker order, env var names. | Staging deployment fails or variables are ignored. |

An agent must NOT edit these without `critical_approved: yes` in the ticket (see `coord/PROTOCOL.md`).

## 9. Known debt and traps
- **Backoffice auth differs from the docs.** `docs/integrations/diddibackoffice.md` recommends a service token plus `X-Backoffice-Actor` / `X-Backoffice-Reason`. The code (`BackofficeTokenVerifier`) only accepts a token with `token_type = "user"` and a `permissions` claim, and never reads those two headers. See `INTEGRATIONS.md` section 5.
- **Handoff is in-memory only.** `update_backoffice_handoff` looks the case up in the in-memory repository and takes no DB session. With a real database it returns 404 `CASE_NOT_FOUND` for persisted cases, and the mode is lost on restart.
- **Silent in-memory fallback.** If `DATABASE_URL` is empty the API still accepts writes and loses them on restart. `REQUIRE_DEPENDENCIES=true` only makes `/health/ready` return 503.
- **`/health/ready` does not connect to anything.** It only checks that `DATABASE_URL` and `REDIS_URL` are set.
- **`/metrics` on the API needs `METRICS_BEARER_TOKEN`; empty means the route answers 404.** (Request correlation and OTLP tracing are in place since ticket 181, see section 9b.)
- **JWKS fetched per request.** Both verifiers create a new `PyJWKClient` on every call, so there is no key cache.
- **Import-time state.** `settings`, the manifest, context providers and the DiddiFiles client are built once at import. Changing env vars needs a restart; client defaults are frozen at import.
- **Event names in the manifest that the code does not emit as written.** The repository emits `support.sos.started`, `support.sos.completed`, `support.sos.notification.retry`, `support.action.updated`, `support.case.attachment.referenced` (a `.v1` suffix is added on publish). The manifest lists `support.sos.escalated.v1` and `support.action.failed.v1`, which no code path produces.
- **Payload whitelist fallback.** Event types outside the five case events keep only `case_id`, `status`, `agent_id`, so SOS and action events are published almost empty.
- **Scope names drift.** The code checks `diddi-support:actions:write`, which is not in the manifest `identity.scopes`. The manifest lists `diddi-support:audit:read` and `diddi-support:sos:operate`, which no route checks.
- **`SOS_ESCALATION_AFTER_SECONDS`** exists in settings; no code using it was found.
- **General cases have no context.** A case without `origin_service` returns 404 `CONTEXT_PROVIDER_NOT_CONFIGURED` on the context routes.
- **Old header comment.** `migrations/0001_support_foundation.sql` says "apply once PostgreSQL wiring lands"; the runner now applies it.
- `README.md` lists only the three initial endpoints; the real list is in `docs/api/openapi.json` and the manifest.

## 9b. Request correlation (standard section 10, ticket 181)
All in `src/diddi_support/core/observability/`. Domain and application never read headers, ContextVars or OpenTelemetry.
| Piece | Where |
|---|---|
| P1 incoming (regex `[A-Za-z0-9._-]{1,128}`, alias only when absent, W3C `traceparent`, `X-Request-ID` on every response incl. crash 500, access line) | `request_logging.py`; wrapped around the app in `main.py` (outermost layer) |
| P2 store (one ContextVar, reset in `finally`) | `context.py`. Routers call `get_request_id()`; nothing re-reads the header |
| P3 logs (root JSON formatter, ids on every line, uvicorn access log off: `--no-access-log` in `Dockerfile`) | `logging.py`, `configure_logging()` in `main.py` and `ops/outbox_worker.py` |
| P4 outgoing (`X-Request-ID` on every httpx call, tracing on or off; allow-list hook `_propagate_to`) | `tracing.py` `install_request_id_propagation()` |
| P5 async (ids captured when the outbox row is inserted, put in the Redis envelope, restored around each publish; one execution id per worker run) | `async_context.py`; capture = `before_insert` listener at the end of `infrastructure/persistence/models.py`; envelope in `infrastructure/outbox.py`; row key `_ctx` in `payload` (never published) |
| P6 logs (OTLP HTTP/protobuf export of the same JSON event, `OTEL_EXPORTER_OTLP_[LOGS_]ENDPOINT`, headers from `OTEL_EXPORTER_OTLP_HEADERS`, empty = off) | `logging.py` `_configure_otlp_logs()` |
| P6 tracing (OTLP HTTP/protobuf, `OTEL_EXPORTER_OTLP_[TRACES_]ENDPOINT`, empty = off, ParentBased 10 % when `ENVIRONMENT=production`, spans keep only a short attribute list) | `tracing.py` `configure_tracing()` |
Tests: `tests/test_observability_v1.py`.

## 10. Graph
`graphify-out/GRAPH_REPORT.md` = overview. Ask the graph instead of re-reading files:
`graphify query "<question>"`, `graphify explain "<Symbol>"`, `graphify path "A" "B"`.
The graph was built from commit `48d31efe`. God nodes: `PostgresSupportCaseRepository`, `BackofficePrincipal`, `ServicePrincipal`, `SupportCase`, `SosAlert`, `SupportAction`, `require_support_service()`, `BusinessContext`.
