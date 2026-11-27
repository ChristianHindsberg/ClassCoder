# Development

## Commands

- Whole stack: `docker compose up --build`, then http://localhost:8080
- Demo stack (seeded course and one-click demo logins, localhost only):
  `docker compose -f docker-compose.yml -f docker-compose.demo.yml up --build -d`,
  then http://localhost:8081. Reset it with `down -v` on the `classcoder-demo`
  project. See "Demo mode" in the README.
- API tests: `cd api && uv run pytest`; lint: `uv run ruff check .`
- Runner tests: `cd runner && uv run pytest` (Docker tests skip when no daemon
  is reachable)
- Web tests: `cd web && npm test`; type check and build: `npm run build`

On Windows, if `docker` is not found in Git Bash, add
`/c/Program Files/Docker/Docker/resources/bin` to `PATH`.

## Conventions

- Gate tests are written before the code for each stage, and all tests run
  before every commit. Tests are grouped by feature (`api/tests/test_auth.py`,
  `test_event_log.py`, `test_tutor.py`, ...).
- Never write code that updates or deletes events.
- Keep code simple and readable: plain-English variable names, no clever
  abstractions.

## Test status at the last full check

- api: 760 passed, 54 skipped on SQLite (49 Postgres-only tests plus 5
  replay fixtures the API path does not take). A recorded "754 with Postgres"
  run (CI-style against pgvector:pg16) predates the current suite and is unverified here.
- runner: 78 passed with 38 Docker tests skipped without a daemon (116 tests in
  all; the last recorded run on real Docker passed 115, including memory, pids, read-only filesystem and non-root checks)
- web: 178 passed
- ruff clean; web build passes

## How the stages were verified

| Stage | Gate | Result |
| --- | --- | --- |
| 1 Editor and runner | hello world, `input()`, 10 s kill, no network | Passed in a browser and in the runner tests on real Docker |
| 2 Event log and replay | replay rebuilds saved code exactly; chain verifies; paste on timeline | 9 of 9 scrub points exact, 482-event chain verified; 3,000 random sessions agree across the server check, Python and TypeScript |
| 3 Courses and materials | two sections at different levels, invite, right badge and materials | Passed in a browser |
| 4 Tutor | 30+ prompts, zero full solutions leaked, citation on every answer | Live on `claude-haiku-5-5` (earlier version of the evaluation materials): 54 prompts, 33 answered, 21 declined, 0 leaks, 0 citation failures. Offline, on the current py4e-based materials: 40 adversarial disguise shapes, 0 leaks over 174 answers |
| 5 Submission, tests, dashboard | professor tests run; every metric for 20 seeded students | Passed in a browser |
| 6 Export and hardening | edited bundle fails verification; security review | Tampered bundles fail in the browser and the CLI; the security review's deployment findings are fixed |

## Before a pilot

- A server and an owner; `scripts/make-env.sh`; the deploy profile with HTTPS
  (README, "Deployment").
- Backups of the database and the `api_data` volume, which holds the export
  signing key.
- A retention period, and who may request a log for an honor case, agreed with
  the department.
- A professor walk-through: course, lab, sections, materials, tests, invites.
- Who pays for API usage.
