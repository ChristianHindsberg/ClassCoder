# ClassCoder

A self-hosted, browser-based coding environment for intro CS labs that records how each student wrote their code, with an AI tutor that is limited per lab section.

**The question.** Intro labs are short and any chatbot can finish them instantly, so students are unsure what is allowed and professors cannot see how the work was done. ClassCoder lets every lab section state exactly which materials and which level of AI help are allowed, and records the student's work process (edits, pastes, runs, tutor questions) in a tamper-evident log, so students can show how they wrote their code.

Everything runs on one lab server with Docker Compose. The only call that leaves campus is the tutor's request to the Claude API, which sends no names or emails.

A replay is evidence of process, not proof of innocence. ClassCoder shows facts and never produces an "AI probability" score; people judge.

![Replay of a demo student's work, stepping through all 60 recorded events](docs/img/replay.gif)

*A professor stepping through one demo student's recorded work, event by event: edits, runs, a 90-character paste from outside the editor (highlighted) and the submission. From the [demo stack](#demo-mode); all accounts and work in these images are invented demo data.*

| Student workspace | Professor dashboard | Replay |
|---|---|---|
| [![Student workspace with a finished run and the section's allowed notes](docs/img/workspace.png)](docs/img/workspace.png) | [![Lab dashboard with per-student counts](docs/img/dashboard.png)](docs/img/dashboard.png) | [![Replay of a student's work with the event timeline](docs/img/replay.png)](docs/img/replay.png) |
| A level-2 section: the code ran in the sandbox, and the Materials tab shows the only notes this section allows. Task, Tutor, Tests and Submit are the other tabs. | Counts from the record per student: active time, runs, pastes from outside, AI (tutor) questions, tests passed, and whether the replay matches the submission. | The timeline marks each run, the paste and the submission (this student asked the tutor nothing); the right panel shows the selected event. |

## What it does, and how it was checked

- **Sandboxed runs.** Student code runs only in a fresh container per run: no network, read-only base filesystem, 256 MB, 10 s, non-root. Checked by the runner tests on real Docker (115 passed at the last recorded Docker run, which needs a daemon and is not repeated here; the suite now has 116 tests, 38 of them Docker-only).
- **Tamper-evident event log.** Every edit, paste and run is appended to a per-workspace hash chain; the database role the app uses cannot update or delete events. Replay rebuilds the saved code exactly: the shared sessions in `fixtures/sessions/` replay to the same files in Python, through the API and in TypeScript (api and web tests). One-off checks during the build, not scripted in this repo: 9 of 9 scrub points exact in a browser, a 482-event chain verified, and 3,000 random sessions agreeing across the server, Python and TypeScript.
- **Signed exports.** A student's record exports as an Ed25519-signed bundle that anyone can verify with only the public key; an edited bundle fails verification in the browser and the CLI.
- **A tutor with limits.** The code-line limit and AI level are set per section, and every answer cites the course materials. Live on `claude-haiku-5-5` (one recorded run on an earlier version of the evaluation materials, before they were replaced with the py4e-based set; needs an API key, not re-run, results file not committed): 54 prompts (33 answered, 21 declined) with 0 full solutions leaked and 0 missing citations. Offline, on the current materials, the 54 prompts pass in fake mode and 40 adversarial disguise shapes gave 0 leaks over 174 answers (`cd api && uv run python -m eval.run_tutor_eval --adversarial`; see [api/eval/README.md](api/eval/README.md)).
- **Professor view.** Courses, sections, invites, materials, pytest and io tests, a dashboard over all students and a replay of each student's work.

Tests (re-run for this release): api 760 passed and 54 skipped on SQLite (49 of the skips are Postgres-only tests that CI runs; the recorded "754 with Postgres" figure is from an earlier run and does not match the current 49 Postgres tests, so treat it as unverified), runner 78 passed with 38 Docker tests skipped without a daemon, web 178. Details: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Quick start

Needs Docker with Compose v2 (Docker Desktop on Windows/macOS, Docker Engine on Linux).

```sh
sh scripts/make-env.sh        # writes .env with fresh random secrets (Windows: .\scripts\make-env.ps1)
docker compose up --build
```

`make-env` copies `.env.example` to `.env`, fills in a new 64-character random value for each of the four secrets and sets `COOKIE_SECURE=false` (with a comment), because the local app is plain `http://localhost:8080` and the browser would drop an HTTPS-only cookie. It refuses to overwrite an existing `.env`. Copying `.env.example` by hand does not work: its placeholder secrets are refused at start-up.

Open http://localhost:8080. The first start builds four images (web, api, runner, and the sandbox image the runner starts for each run) and runs the database migrations, so give it a few minutes.

Create the first professor, in a second terminal:

```sh
docker compose exec api python -m app.cli create-user --role professor --email prof@example.edu --name "Prof Example"
```

It prints a temporary password (or pass `--password`). The professor then creates a course and invites students with an invite link; there is no email sending.

To try the app with ready-made data, use the separate demo stack ([Demo mode](#demo-mode)), not this one: demo accounts have a known password, so `seed-demo` refuses to run outside demo mode, and with demo mode off no `@demo.classcoder` account can log in.

Stop with `docker compose down`. `docker compose down -v` also deletes the database and the data volume, including the export signing key.

### Demo mode

For testing and demos without setting up accounts. It runs as its own Compose project (`classcoder-demo`, own volumes and networks, port 8081), next to the normal stack and without touching its data or `.env`:

```sh
docker compose -f docker-compose.yml -f docker-compose.demo.yml up --build -d
```

Open http://localhost:8081. The first start seeds a demo course ("Intro to Python (demo)") with a lab due in a week, three sections at AI levels 0, 1 and 2, Markdown notes on levels 1 and 2, an io and a pytest test, 20 fake students with recorded work, and named accounts. The login page shows a **Demo accounts** panel; one click logs in, and every page shows a "Demo mode" banner.

| Account | Email | What it shows |
| --- | --- | --- |
| Professor | professor@demo.classcoder | owns the course: dashboard, replays, course admin |
| Co-professor | coprofessor@demo.classcoder | professor in the same course |
| Admin | admin@demo.classcoder | admin role, not enrolled (can create courses) |
| Ada Lovelace | ada.lovelace@demo.classcoder | submitted, 3 tutor questions, tests pass |
| Alan Turing | alan.turing@demo.classcoder | external paste in 1b, submitted, pytest test fails |
| Grace Hopper | grace.hopper@demo.classcoder | in progress (two sections), not submitted |
| Katherine Johnson | katherine.johnson@demo.classcoder | submitted, 2 tutor questions |
| Margaret Hamilton, Edsger Dijkstra | margaret.hamilton@, edsger.dijkstra@demo.classcoder | fresh: not started, first-login notice still to accept |

In the demo stack, all demo accounts (and `student01` to `student20@demo.classcoder`) also accept the password `classcoder-demo`. The tutor uses the fake provider, so a demo costs nothing; for the real Claude tutor start it with `DEMO_MODEL_PROVIDER=claude` in front of the command (it uses `ANTHROPIC_API_KEY` from `.env`).

**Reset:** `docker compose -f docker-compose.yml -f docker-compose.demo.yml down -v`, then `up` again. The event log is append-only and the app's database role cannot delete events, so there is no in-app reset; wiping the demo project's own volumes is the only clean one, and it cannot reach the normal stack's volumes.

**Safety.** A demo login skips the password, so demo mode refuses to run anywhere that looks like a real deployment:
- `config-check` refuses to start it unless `COOKIE_SECURE=false`, `CLASSCODER_DOMAIN` is empty, `COMPOSE_PROFILES` has no `deploy`, and `DEMO_WEB_PUBLISH` (default `127.0.0.1:8081`) is bound to `127.0.0.1`, `localhost` or `[::1]`. Caddy is disabled in the demo file.
- The api itself refuses to start with `DEMO_MODE=true` together with `COOKIE_SECURE=true`, a `CLASSCODER_DOMAIN`, or a `DEMO_WEB_PUBLISH` off the local machine (so skipping `config-check` with `--no-deps` does not help).
- `/api/demo/*` exists only in demo mode (404 otherwise). It answers only requests addressed to `localhost`, `127.0.0.1` or `[::1]` that come straight from this machine (loopback or the demo network's Docker gateway, 172.30.90.1) and carry no proxy headers (`Forwarded`, `Via`, `X-Forwarded-Host`, or a client-sent `X-Forwarded-For`, `X-Real-IP` or `X-Forwarded-Proto`, which the demo nginx passes on under `X-Demo-Client-*` names). It logs in only the fixed demo accounts above (never any other user, not even one with a `@demo.classcoder` email), and keeps the cross-site check and a rate limit.
- With demo mode off (the normal stack), `@demo.classcoder` accounts cannot log in with their password, accept invites, use reset links or keep a session, and `seed-demo` refuses to run. The demo seed also refuses a database that already has non-demo accounts.

**Never put the demo stack behind a reverse proxy or a tunnel** (nginx, Caddy, ngrok, Cloudflare Tunnel and the like): anyone who reaches it could log in as any demo account. Never set `DEMO_MODE` on a server students use.

### Services

| Service | What it does | Reachable from |
| --- | --- | --- |
| `web` | nginx serving the React app, proxies `/api/` (and WebSockets) to `api` | host port 8080 (localhost only by default, `WEB_PUBLISH`) |
| `api` | FastAPI; runs `alembic upgrade head` on start | `web`, `caddy` |
| `db` | Postgres 16 + pgvector | `api` only (internal network) |
| `runner` | Starts one sandbox container per run through the Docker socket | `api` only (internal network) |
| `config-check` | Refuses to start the stack with placeholder or short secrets, then exits | none |
| `sandbox-image` | Builds `classcoder-sandbox:latest` during `up --build`, then exits | none |
| `caddy` | HTTPS reverse proxy, `deploy` profile only | host ports 80 and 443 |

A one-shot `config-check` service (`scripts/check-config.sh`, busybox) runs first; `db`, `runner` and `api` start only after it succeeds.

Configuration lives in `.env`; `.env.example` documents every variable. Compose refuses to start if `POSTGRES_PASSWORD`, `DB_OWNER_PASSWORD`, `DB_APP_PASSWORD` or `RUNNER_TOKEN` is missing, and `config-check` (and the db init script) refuse any of them that still contains `change-me` or is shorter than 32 characters. The tutor uses a fake provider until you set `MODEL_PROVIDER=claude` and `ANTHROPIC_API_KEY`.

The database has two roles: `classcoder_owner` owns the schema and runs migrations; `classcoder_app` is what the api runs as, and it has no UPDATE, DELETE or TRUNCATE rights on the `events` table. The db init script (`db/init/`) creates both on the first start of an empty volume only.

## Development

Each service can be worked on outside Docker. The api and runner use [uv](https://docs.astral.sh/uv/) and Python 3.12; the web app uses Node 22.

```sh
# api (SQLite and the fake tutor by default; no Postgres needed for most tests)
cd api
uv run pytest
uv run ruff check .
uv run uvicorn app.main:app --reload --port 8000

# runner (Docker tests skip when no Docker daemon is reachable)
cd runner
docker build -t classcoder-sandbox:latest sandbox
uv run pytest
uv run ruff check .

# web
cd web
npm ci
npm test
npm run build
npm run dev
```

The api's Postgres tests (the events append-only check) run when `MIGRATION_DATABASE_URL` and `PG_APP_DATABASE_URL` point at a Postgres with the two roles; see the `api` job in `.github/workflows/ci.yml`, which creates them with `db/init/01-create-roles.sh`.

CI (`.github/workflows/ci.yml`) runs the api, runner and web tests, then a Compose smoke test that checks the `.env.example` placeholders are refused, generates a `.env` with `scripts/make-env.sh`, builds everything and checks that the login page (with its security headers) and `/api/health` (database and runner both true) answer.

## Deployment

On a Linux server with Docker Engine and Compose:

1. Point a DNS name (for example `classcoder.cs.example.edu`) at the server and open ports 80 and 443. Caddy uses them to get and renew a Let's Encrypt certificate automatically. If the server is not reachable from the internet, give Caddy a certificate from your campus CA instead (a `tls cert.pem key.pem` line in `Caddyfile`, with the files mounted into the container).
2. `sh scripts/make-env.sh` (fresh random secrets; to set one by hand use `openssl rand -hex 32`: at least 32 characters, letters and digits only, since they go into database URLs), then edit `.env` and set:
   - `CLASSCODER_DOMAIN=classcoder.cs.example.edu`,
   - `COOKIE_SECURE=true` (make-env wrote `false` for local use), so session cookies are HTTPS-only and use the `__Host-` prefix,
   - `COMPOSE_PROFILES=deploy`, so every `docker compose` command includes the `caddy` service (the same as passing `--profile deploy` each time),
   - `MODEL_PROVIDER=claude` and `ANTHROPIC_API_KEY` if the tutor should use Claude,
   - `MAX_CONCURRENT_RUNS` to the number of CPU cores minus one on a small server (default 8; on a 4-core machine use 3), so student programs cannot starve the api and database.
3. `docker compose up -d --build`, then create the first professor as in the quick start.

Compose cannot switch `COOKIE_SECURE` on by profile, which is why it is a separate line in `.env`. The api and compose default to `true`; with `COOKIE_SECURE=true` on plain `http://localhost:8080` login fails, because the browser drops the cookie, so the local `.env` sets `false`. Never run a server with `false`.

Port 8080 stays bound to 127.0.0.1 on the server, so users go through Caddy. Leave `WEB_PUBLISH` at its default. Caddy passes the browser's `Host` header through unchanged and sets `X-Forwarded-Proto: https` and `X-Forwarded-For`; nginx believes those two headers only from Caddy's fixed address (172.30.80.10), so the api sees the real scheme and client address, and rate limits apply per real client.

## Security notes

- **Secrets must be generated.** Use `scripts/make-env.sh` or `scripts/make-env.ps1`. Placeholder (`change-me`) and short (under 32 characters) secrets are refused at start-up. Database passwords are fixed when the db volume is first created; changing them later needs `ALTER ROLE` (or `docker compose down -v`, which deletes all data).
- **Local users on the host can reach the "internal" networks.** Docker's `internal: true` only stops containers from reaching the outside; the host itself can still connect to the db and runner containers. Postgres refuses the host's gateway address and accepts the two ClassCoder roles only from the database network (`db/pg_hba.conf`; `postgres` only on the container's local socket), and the runner requires `RUNNER_TOKEN`. But anyone with a shell on the server who can read `.env` or use Docker controls everything. **Do not give untrusted users shell accounts on the server.**
- **The runner has root-equivalent access to the host.** It mounts `/var/run/docker.sock` to start sandbox containers, and its own process runs as root inside its container (the socket is root-equivalent anyway). Its container has a read-only filesystem with no writable directories at all and no Linux capabilities (`cap_drop: ALL`), sits on an internal network that only the api can reach, and requires `RUNNER_TOKEN`. Treat the server as single-purpose. Student code itself runs in separate sandbox containers: no network, read-only, 256 MB, 10 s, non-root.
- **Request limits (`web/nginx.conf`).** Request bodies are limited to 1 MB, except material uploads (26 MB). `/api/` allows 120 requests/s per client IP with a burst of 1200, sized so a lab of about 60 students behind one campus NAT address (events every 2 s, autosave every 3 s) is never throttled. `/api/auth/login` and `/api/invites/` allow 300 requests per minute per IP after a burst of 300, so a whole NAT-ed lab can log in at the start of class even with typos (checked once by hand, not scripted here: 60 students, 150 requests). Password guessing is limited by the API itself: 10 failures per account and address, 100 per account and 300 per address. Over-limit requests get HTTP 429. Invite tokens are replaced by `[token]` in the access log (URI and Referer).
- **Security headers are set by nginx**, so they apply both locally and behind Caddy, and nginx drops any copy the api sends so nothing is duplicated: `Content-Security-Policy` (`default-src 'self'`, scripts only from the app itself, inline styles allowed for Monaco and xterm, workers from `'self'` and `blob:`, no framing, no plugins), `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY`. Caddy adds only `Strict-Transport-Security` (HTTPS only) and removes the `Server` header.
- **The web container** runs nginx with a read-only filesystem (tmpfs for its cache, pid and temp directories) and only the `CHOWN`, `SETUID` and `SETGID` capabilities, which the nginx master needs to start its workers as the unprivileged `nginx` user.
- **Fixed network addresses.** The `frontend` (172.30.80.0/24) and `database` (172.30.81.0/24) networks have fixed subnets because `web/nginx.conf` and `db/pg_hba.conf` refer to them. If they clash with a campus network, change them in `docker-compose.yml` and in those two files. Only one ClassCoder stack can run per Docker host (the demo stack, `docker-compose.demo.yml`, uses its own subnets 172.30.90.0/24 and 172.30.91.0/24 so it can run next to it).
- **Professor pytest results are advisory.** Professor tests run in the sandbox together with the student's code, so a student program can still fake a pass (for example by exiting early in a way that looks like success). Use test results as feedback and as a pointer for where to look, not as grades on their own.

## Backups

Two things hold state, and both need backing up:

- **The database** (accounts, courses, workspaces, the event log):

  ```sh
  docker compose exec -T db pg_dump -U postgres -d classcoder -Fc > classcoder-$(date +%F).dump
  ```

  To restore, start from an empty db volume and bring up only the db, so the api has not run its migrations yet:

  ```sh
  docker compose up -d --wait db
  docker compose exec -T db pg_restore -U postgres -d classcoder < classcoder-YYYY-MM-DD.dump
  docker compose up -d
  ```

  The api's migration step re-applies the app role's grants (and the revokes on `events`) every time it starts.

- **The `api_data` volume** (`/data` in the api container): uploaded materials and the **Ed25519 export signing key** (`/data/keys`). Losing the key means bundles exported earlier can no longer be checked against this server's key, and new bundles will be signed with a new one. Copy it somewhere safe and private:

  ```sh
  docker run --rm -v classcoder_api_data:/data:ro -v "$PWD:/backup" alpine \
    tar czf /backup/classcoder-data-$(date +%F).tgz -C /data .
  ```

  Restore by extracting into the volume while the api is stopped:
  `docker run --rm -v classcoder_api_data:/data -v "$PWD:/backup" alpine tar xzf /backup/classcoder-data-YYYY-MM-DD.tgz -C /data`.

Every backup must include **both** the database dump and the `api_data` volume with the signing key: without the key, a restored server signs new bundles with a new key and earlier bundles no longer match it. Keep backups as private as the database itself: they contain student work and the private signing key.

## Data retention

Event logs are kept for the term plus one year, to cover honor cases, and then deleted. This period is still to be confirmed with the department, and who may request a log for an honor case (and how) is to be agreed with the EC before the pilot. Deletion is done by an administrator as the database owner after the retention period; the app itself has no code path that deletes events.

## Repository layout

```text
api/        FastAPI backend: auth, courses, event log and hash chain, replay, tutor, export (Python 3.12, uv)
api/eval/   Tutor evaluation set, adversarial prompts and grader
runner/     Sandbox runner service and the sandbox image
web/        React + Vite + TypeScript app (Monaco editor, xterm.js)
db/         Postgres role setup and pg_hba.conf
fixtures/   Shared replay sessions and signed export bundles used by the Python and TypeScript tests
scripts/    make-env, config check
docs/       ARCHITECTURE.md (stack, design decisions, known limits), DEVELOPMENT.md (commands, test status, stage gates)
```

## Limitations

- Not yet piloted with a real class; the pilot checklist is in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- Professor pytest results are advisory (see Security notes).
- The tutor's code cap is per answer, so a student can collect a few lines per question across many questions, and plain-English descriptions of an algorithm are not filtered.
- The runner mounts the Docker socket, so the server must be single-purpose.
- Rate limits and quotas are per API process.

The full list is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Credits

The tutor evaluation's lecture notes, lab prompts and reference solutions (`api/eval/materials/`, `api/eval/dataset.json`, `api/eval/solutions/`) are adapted from the [Python for Everybody](https://www.py4e.com) lecture slides by Charles R. Severance, University of Michigan ([github.com/csev/py4e](https://github.com/csev/py4e)), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Details and changes are in [api/eval/materials/CREDITS.md](api/eval/materials/CREDITS.md).

## License

MIT, see [LICENSE](LICENSE), except the adapted py4e evaluation materials above, which are CC BY 4.0. Uses the [Claude API](https://docs.anthropic.com/) for the tutor (optional; a fake provider is the default).
