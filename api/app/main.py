"""FastAPI app: startup checks, the cross-site request guard, optional API docs and the routers."""

import logging
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import demo
from app.config import get_settings
from app.db import get_engine
from app.export import signing_key
from app.routes import auth, courses, dashboard, labs, records, workspaces
from app.routes import demo as demo_routes
from app.runner_client import RunnerClient, get_runner

log = logging.getLogger("app")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    demo.refuse_unsafe_demo_mode(settings)
    settings.materials_dir.mkdir(parents=True, exist_ok=True)
    signing_key()  # create the export signing key on first start
    if not settings.cookie_secure:
        log.warning(
            "COOKIE_SECURE is false: login cookies are sent over plain http. "
            "Use this only for local development, never on a server students use."
        )
    if settings.demo_mode:
        log.warning(
            "DEMO_MODE is on: demo accounts can log in without a password. Never use it with real students."
        )
        demo.ensure_demo_data()
    yield


def is_cross_site(headers) -> bool:
    """Sec-Fetch-Site is sent by every current browser; Origin is the fallback for older ones.
    A request with neither (curl, the CLI, tests) is not from a browser page and passes."""
    fetch_site = headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site not in ("same-origin", "none")
    origin = headers.get("origin")
    if origin is None:
        return False
    origin_host = urlsplit(origin).netloc.lower()
    return origin_host != (headers.get("host") or "").lower()


def _require_docs() -> None:
    if not get_settings().enable_api_docs:
        raise HTTPException(404, "Not Found")


def build_app() -> FastAPI:
    """The API. The demo routes are only added when DEMO_MODE is on, and then only if the other
    settings are safe for it (app/demo.py); otherwise this raises."""
    settings = get_settings()
    demo.refuse_unsafe_demo_mode(settings)
    # The docs routes are added below, and only answer when ENABLE_API_DOCS is true.
    new_app = FastAPI(
        title="ClassCoder API", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    for module in (auth, courses, labs, workspaces, records, dashboard):
        new_app.include_router(module.router)
    if settings.demo_mode:
        new_app.include_router(demo_routes.router)

    @new_app.middleware("http")
    async def refuse_cross_site_writes(request, call_next):
        """CSRF protection on top of SameSite=Strict cookies: no state change from another site."""
        if (
            request.method not in SAFE_METHODS
            and request.url.path.startswith("/api/")
            and is_cross_site(request.headers)
        ):
            return JSONResponse({"detail": "Cross-site requests are not allowed."}, status_code=403)
        return await call_next(request)

    @new_app.get("/api/openapi.json", include_in_schema=False, dependencies=[Depends(_require_docs)])
    async def openapi_schema():
        return new_app.openapi()

    @new_app.get("/api/docs", include_in_schema=False, dependencies=[Depends(_require_docs)])
    async def api_docs():
        return get_swagger_ui_html(openapi_url="/api/openapi.json", title="ClassCoder API")

    @new_app.get("/api/health")
    async def health(runner: RunnerClient = Depends(get_runner)):
        try:
            with get_engine().connect() as connection:
                connection.execute(text("SELECT 1"))
            database = True
        except Exception:
            database = False
        return {
            "status": "ok" if database else "degraded",
            "database": database,
            "runner": await runner.healthy(),
            # The web app shows a "Demo mode" banner and the demo login panel when this is true.
            "demo_mode": get_settings().demo_mode,
        }

    return new_app


app = build_app()
