#!/bin/sh
# Writes .env from .env.example with fresh random secrets (64 hex characters each) for
# POSTGRES_PASSWORD, DB_OWNER_PASSWORD, DB_APP_PASSWORD and RUNNER_TOKEN, and sets
# COOKIE_SECURE=false for the local quick start on http://localhost:8080.
# Refuses to overwrite an existing .env. Usage, from anywhere:  sh scripts/make-env.sh
set -eu

repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
template="$repo_dir/.env.example"
target="$repo_dir/.env"

if [ -e "$target" ]; then
    echo "make-env: $target already exists; not overwriting it." >&2
    echo "make-env: delete or rename it first if you really want new secrets (the database" >&2
    echo "make-env: keeps its old passwords until you also run 'docker compose down -v')." >&2
    exit 1
fi
if [ ! -f "$template" ]; then
    echo "make-env: $template not found." >&2
    exit 1
fi

new_secret() {
    if command -v openssl > /dev/null 2>&1; then
        openssl rand -hex 32
    else
        od -An -tx1 -N32 /dev/urandom | tr -d ' \n'
        echo
    fi
}

POSTGRES_PASSWORD="$(new_secret)"
DB_OWNER_PASSWORD="$(new_secret)"
DB_APP_PASSWORD="$(new_secret)"
RUNNER_TOKEN="$(new_secret)"
export POSTGRES_PASSWORD DB_OWNER_PASSWORD DB_APP_PASSWORD RUNNER_TOKEN

for value in "$POSTGRES_PASSWORD" "$DB_OWNER_PASSWORD" "$DB_APP_PASSWORD" "$RUNNER_TOKEN"; do
    if [ "${#value}" -lt 32 ]; then
        echo "make-env: could not generate a random secret." >&2
        exit 1
    fi
done

umask 077
temp_file="$target.tmp.$$"
trap 'rm -f "$temp_file"' EXIT

awk '
    /^POSTGRES_PASSWORD=/ { print "POSTGRES_PASSWORD=" ENVIRON["POSTGRES_PASSWORD"]; next }
    /^DB_OWNER_PASSWORD=/ { print "DB_OWNER_PASSWORD=" ENVIRON["DB_OWNER_PASSWORD"]; next }
    /^DB_APP_PASSWORD=/   { print "DB_APP_PASSWORD=" ENVIRON["DB_APP_PASSWORD"]; next }
    /^RUNNER_TOKEN=/      { print "RUNNER_TOKEN=" ENVIRON["RUNNER_TOKEN"]; next }
    /^COOKIE_SECURE=/ {
        print "# Local quick start on http://localhost:8080 (no HTTPS): the browser would drop a"
        print "# secure cookie. Set COOKIE_SECURE=true on a server behind Caddy/HTTPS."
        print "COOKIE_SECURE=false"
        next
    }
    { sub(/\r$/, ""); print }
' "$template" > "$temp_file"

# Never clobber a .env that appeared meanwhile.
if ! ln "$temp_file" "$target" 2> /dev/null; then
    echo "make-env: could not create $target (does it exist now?)." >&2
    exit 1
fi
echo "make-env: wrote $target with fresh secrets. Keep it private; do not commit it."
