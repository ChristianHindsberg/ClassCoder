#!/usr/bin/env bash
# Creates the ClassCoder database and its two roles. Runs once, as the Postgres superuser,
# when the db volume is first initialised (docker-entrypoint-initdb.d). CI runs the same
# script against its Postgres service with PGHOST/PGPASSWORD set.
#
#   classcoder_owner  owns the database and schema; runs migrations (MIGRATION_DATABASE_URL).
#   classcoder_app    what the api connects as (DATABASE_URL). Its table rights are granted by
#                     the migration (api/alembic/env.py): no UPDATE, DELETE or TRUNCATE on events.
#
# It refuses to run (exit 1) if a password is missing, still a "change-me" placeholder, or
# shorter than 32 characters. Generate a .env with scripts/make-env.sh or scripts/make-env.ps1.
set -euo pipefail

weak=0
for name in POSTGRES_PASSWORD DB_OWNER_PASSWORD DB_APP_PASSWORD; do
    value="${!name:-}"
    if [ -z "$value" ]; then
        echo "01-create-roles: $name is not set." >&2
        weak=1
    elif [[ "${value,,}" == *change-me* ]]; then
        echo "01-create-roles: $name is still the placeholder from .env.example." >&2
        weak=1
    elif [ "${#value}" -lt 32 ]; then
        echo "01-create-roles: $name is too short (${#value} characters, need at least 32)." >&2
        weak=1
    fi
done
if [ "$weak" -ne 0 ]; then
    echo "01-create-roles: refusing to create the database with weak passwords." >&2
    echo "01-create-roles: run scripts/make-env.sh, then 'docker compose down -v' and start again." >&2
    exit 1
fi

# Passwords go in as psql variables (:'name' quotes them safely), never pasted into SQL text.
psql -v ON_ERROR_STOP=1 \
    --username "${POSTGRES_USER:-postgres}" \
    --dbname postgres \
    -v owner_password="$DB_OWNER_PASSWORD" \
    -v app_password="$DB_APP_PASSWORD" <<'EOSQL'
CREATE ROLE classcoder_owner LOGIN PASSWORD :'owner_password';
CREATE ROLE classcoder_app LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE DATABASE classcoder OWNER classcoder_owner;
REVOKE ALL ON DATABASE classcoder FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE classcoder TO classcoder_app;

\connect classcoder
-- pgvector needs a superuser to install; the migration's CREATE EXTENSION IF NOT EXISTS is then a no-op.
CREATE EXTENSION IF NOT EXISTS vector;
-- Postgres 16: public schema belongs to the database owner and PUBLIC cannot create in it.
-- Make that explicit so the app role can never create or alter tables.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
EOSQL

echo "ClassCoder database, classcoder_owner and classcoder_app created."
