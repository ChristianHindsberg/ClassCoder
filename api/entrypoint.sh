#!/bin/sh
# Migrate as the schema owner (MIGRATION_DATABASE_URL), then serve as the app role (DATABASE_URL).
set -e

alembic upgrade head

# The serving process must not hold the owner's credentials: only the app role, which cannot
# change or delete events, is left in its environment.
unset MIGRATION_DATABASE_URL DB_OWNER_PASSWORD

# --proxy-headers: the client address for login limits comes from X-Forwarded-For, which the web
# container's nginx sets (it overwrites any value a client sent). The api port is only reachable
# inside the Compose network, so the header is trusted from any peer there.
# --ws-max-size: the largest WebSocket message accepted (1 MiB); a start message holds all files.
# --no-access-log: uvicorn's access log prints every path in full, and invite and password reset
# paths hold one-time tokens. nginx (web/nginx.conf) already logs every request with those tokens
# replaced by [token], so it is the one access log. Errors are still logged.
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 \
    --proxy-headers --forwarded-allow-ips '*' \
    --ws-max-size 1048576 \
    --no-access-log
