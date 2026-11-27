# Architecture

ClassCoder is a self-hosted coding platform for intro CS labs.

## Stack

- **Backend (`api/`)**: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Postgres 16
  with pgvector. Managed with uv.
- **Runner (`runner/`)**: a separate FastAPI service that uses the Docker SDK to
  start one sandbox container per run.
- **Frontend (`web/`)**: React, Vite and TypeScript, with the Monaco editor and
  xterm.js.
- **AI tutor**: all model access goes through the `ModelProvider` interface
  (`api/app/tutor/provider.py`). `ClaudeProvider` uses `claude-haiku-5-5`;
  embeddings are computed locally. Tests and CI use a fake provider and need no
  API key.
- **Login**: a professor invite link, then email and password. No SSO, no SMTP.

## Design decisions

These are expensive to change later, so they were fixed before the build.

1. Four Compose services: `web`, `api`, `db` and `runner`. Caddy is added for
   the deploy profile.
2. Only the runner executes student code, including professor pytest files. The
   web app and the API never do. Each run gets a fresh container with no
   network, a read-only base filesystem, 256 MB of memory, a 10 s limit and a
   non-root user, and the container is removed afterwards.
3. Two database roles. The owner role runs migrations. The app role gets only
   INSERT and SELECT on `events` (`api/alembic/env.py`), so the event log is
   append-only at the database level.
4. The hash chain is per workspace (`api/app/chain.py`). The server assigns
   `seq` and `server_ts` and appends under a per-workspace lock. The hashed
   format is versioned.
5. The event log is the source of truth; `workspaces.files` is a cache.
   Delta-apply logic exists in Python (`api/app/replay.py`) and TypeScript
   (`web/src/shared/replay.ts`), and both are tested against the shared
   fixtures in `fixtures/sessions/`.
6. Export bundles are signed with an Ed25519 server key (`api/app/export.py`).
   Verification needs only the bundle and the public key.
7. The tutor code-line limit is stored per section, default 3.
8. Student names and emails are never sent to the model provider.

## Known limits

- Professor pytest results are advisory: student code imported by the test can
  still exit early and fake a pass. Reserved config and plugin file names are
  refused and pytest runs isolated from the work dir, but a professor should
  read the code before grading on a result.
- The tutor filter caps code per answer, not per student. A student can collect
  a few lines per question across many questions. Plain-English descriptions of
  an algorithm are not filtered.
- Retrieval has no relevance threshold; declining out-of-materials questions
  depends on the model.
- The runner mounts the Docker socket, which is root-equivalent on the host. The
  runner is internal-only and token-gated and builds every container setting
  itself. A planned next step is gVisor (`runsc`) or a dedicated rootless
  daemon.
- Docker internal networks are reachable from the host. The server must not
  have untrusted shell users; `pg_hba` limits database logins to the database
  network.
- Rate limits and quotas are per API process (one process today).
- A lab open in two tabs or on two devices: the most recently opened one is the
  writer, the other becomes read-only.
- Workspaces created before migration 0004 have no rules recorded until the next
  rule change (no backfill, since events cannot be changed).
- A professor can still use a reset link they made. The record shows it, but
  nothing stops it.
- Invite tokens are stored as they are, so a link can be shown again. Hashing
  them would need a migration and drop that feature.
- A student who only types learns that a section was archived on the next event
  batch (about 2 s), not instantly.
