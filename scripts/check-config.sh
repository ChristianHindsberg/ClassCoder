#!/bin/sh
# Refuses to let ClassCoder start with placeholder or weak secrets. Run by the one-shot
# `config-check` service in docker-compose.yml; db, runner and api only start after it exits 0.
# Each secret must be at least 32 characters and must not contain "change-me".
# Demo mode (DEMO_MODE, set by docker-compose.demo.yml) lets anyone log in to the demo accounts
# without a password, so it is refused unless everything says "local machine": COOKIE_SECURE=false,
# no CLASSCODER_DOMAIN, no deploy profile in COMPOSE_PROFILES, and DEMO_WEB_PUBLISH bound to
# 127.0.0.1, localhost or [::1]. The api checks the first two again when it starts (app/demo.py).
# Generate a good .env with scripts/make-env.sh (or scripts/make-env.ps1 on Windows).
set -u

failed=0
for name in POSTGRES_PASSWORD DB_OWNER_PASSWORD DB_APP_PASSWORD RUNNER_TOKEN; do
    value="$(printenv "$name" || true)"
    if [ -z "$value" ]; then
        echo "config-check: $name is not set." >&2
        failed=1
    elif printf '%s' "$value" | grep -qi "change-me"; then
        echo "config-check: $name is still the placeholder from .env.example." >&2
        failed=1
    elif [ "${#value}" -lt 32 ]; then
        echo "config-check: $name is too short (${#value} characters, need at least 32)." >&2
        failed=1
    fi
done

is_off() {
    case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" in
        ""|false|0|no|off|n|f) return 0 ;;
        *) return 1 ;;
    esac
}

demo_mode="$(printenv DEMO_MODE || true)"
if ! is_off "$demo_mode"; then
    cookie_secure="$(printenv COOKIE_SECURE || true)"
    # Unset counts as true, like the api's default.
    if [ -z "$cookie_secure" ] || ! is_off "$cookie_secure"; then
        echo "config-check: DEMO_MODE is on but COOKIE_SECURE is not false. Demo mode is only for" >&2
        echo "config-check: http://localhost; a .env with COOKIE_SECURE=true is a real deployment." >&2
        failed=1
    fi
    if [ -n "$(printenv CLASSCODER_DOMAIN || true)" ]; then
        echo "config-check: DEMO_MODE is on but CLASSCODER_DOMAIN is set (deploy profile)." >&2
        failed=1
    fi
    case ",$(printenv COMPOSE_PROFILES || true)," in
        *,deploy,*)
            echo "config-check: DEMO_MODE is on but COMPOSE_PROFILES includes deploy." >&2
            failed=1
            ;;
    esac
    case "$(printenv DEMO_WEB_PUBLISH || true)" in
        127.0.0.1:*|localhost:*|"[::1]":*) ;;
        *)
            echo "config-check: DEMO_MODE is on but DEMO_WEB_PUBLISH is not bound to 127.0.0.1," >&2
            echo "config-check: localhost or [::1]; demo logins must not be reachable from the network." >&2
            failed=1
            ;;
    esac
fi

if [ "$failed" -ne 0 ]; then
    echo "config-check: refusing to start. Run scripts/make-env.sh (or scripts/make-env.ps1) to" >&2
    echo "config-check: write a .env with fresh random secrets, or fix the values listed above." >&2
    exit 1
fi
if is_off "$demo_mode"; then
    echo "config-check: secrets look fine."
else
    echo "config-check: secrets look fine; demo mode is on and local only."
fi
