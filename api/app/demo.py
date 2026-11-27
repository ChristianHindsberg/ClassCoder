"""Demo mode: a local stack with ready-made accounts and one-click logins (app/routes/demo.py).

A one-click login skips the password, and every demo account has a known password, so demo mode
and demo accounts must never work where real people log in. The rules:
- the API refuses to start with DEMO_MODE=true unless COOKIE_SECURE=false, CLASSCODER_DOMAIN is
  empty and DEMO_WEB_PUBLISH (if set) is bound to the local machine. scripts/check-config.sh checks
  the same before Compose starts anything;
- with demo mode off, no @demo.classcoder account can log in, accept an invite, use a reset link
  or keep a session (blocked_demo_email), so demo data copied into a real database is inert;
- the demo routes answer only requests addressed to localhost (the Host header), coming straight
  from this machine (the client address is loopback or the demo network's Docker gateway) and
  carrying no sign of a proxy or tunnel in between (is_local_request);
- they log in only the fixed DEMO_ACCOUNTS from app/seed.py, never any other user;
- the demo seed refuses a database that already holds non-demo accounts.
"""

import ipaddress
import logging
from urllib.parse import urlsplit

from fastapi import Request

from app.config import Settings, get_settings

log = logging.getLogger("app")

DEMO_DOMAIN = "demo.classcoder"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
LOCAL_PUBLISH_PREFIXES = ("127.0.0.1:", "localhost:", "[::1]:")
# Headers a proxy or tunnel in front of the demo adds. The demo stack's nginx passes the client's
# own X-Forwarded-For, X-Real-IP and X-Forwarded-Proto on under the X-Demo-Client-* names
# (docker-compose.demo.yml), because it overwrites the originals; Forwarded and Via pass unchanged.
PROXY_HEADERS = (
    "forwarded",
    "via",
    "x-forwarded-host",
    "x-forwarded-server",
    "x-original-host",
    "x-demo-client-forwarded-for",
    "x-demo-client-real-ip",
    "x-demo-client-forwarded-proto",
)


def is_demo_email(email: str | None) -> bool:
    return (email or "").strip().lower().endswith("@" + DEMO_DOMAIN)


def blocked_demo_email(email: str | None) -> bool:
    """True for a demo account while demo mode is off: it may not log in or act in any way."""
    return is_demo_email(email) and not get_settings().demo_mode


def demo_mode_problems(settings: Settings) -> list[str]:
    """Why demo mode may not run with these settings; empty when it may (or when it is off)."""
    if not settings.demo_mode:
        return []
    problems = []
    if settings.cookie_secure:
        problems.append(
            "COOKIE_SECURE is true. Demo mode is only for http://localhost; a server with HTTPS "
            "is a real deployment."
        )
    if settings.classcoder_domain.strip():
        problems.append("CLASSCODER_DOMAIN is set. Demo mode cannot run with the deploy profile.")
    publish = settings.demo_web_publish.strip()
    if publish and not publish.startswith(LOCAL_PUBLISH_PREFIXES):
        problems.append(
            f"DEMO_WEB_PUBLISH is {publish!r}. Demo mode must be bound to 127.0.0.1, localhost or [::1]."
        )
    return problems


def refuse_unsafe_demo_mode(settings: Settings) -> None:
    """Raises if demo mode is on with settings that look like a real deployment."""
    problems = demo_mode_problems(settings)
    if problems:
        raise RuntimeError(
            "Refusing to start: DEMO_MODE=true lets anyone log in as a demo account without a "
            "password. " + " ".join(problems)
        )


def _is_allowed_client(address: str | None, settings: Settings) -> bool:
    if not address:
        return False
    allowed = {item.strip() for item in settings.demo_allowed_clients.split(",") if item.strip()}
    if address in allowed:
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def is_local_request(request: Request) -> bool:
    """True only for a request addressed to localhost, from this machine, with no proxy between."""
    host = request.headers.get("host") or ""
    try:
        hostname = urlsplit("//" + host).hostname
    except ValueError:
        return False
    if hostname not in LOCAL_HOSTS:
        return False
    if any(request.headers.get(name) for name in PROXY_HEADERS):
        return False
    address = request.client.host if request.client else None
    return _is_allowed_client(address, get_settings())


def ensure_demo_data() -> dict:
    """Creates the demo data that is missing. Run at API start-up in demo mode."""
    from app.db import new_session
    from app.seed import ensure_demo_data as seed
    from app.tutor.embeddings import get_embedder

    with new_session() as db:
        result = seed(db, get_embedder())
    if result.get("skipped"):
        log.warning("Demo mode: %s", result["skipped"])
    elif result["created"] or result["added"]:
        log.warning("Demo mode: created the demo course and accounts (%d added).", len(result["added"]))
    return result
