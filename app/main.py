"""OctaveBroadcast web app: admin API, public talk page and avatar media."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db, get_engine, init_db, session_scope
from .maintenance import run_periodically
from .models import Play
from .routers import ads, auth, avatars, intro, plays, runs, scripts, users, workspaces
from .security import ensure_admin_user

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("octavebroadcast")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _asset_version() -> str:
    """A short fingerprint of the app's scripts and styles: it changes whenever a deploy changes any of them."""
    import hashlib

    h = hashlib.sha1()
    for f in sorted(WEB_DIR.rglob("*")):
        if f.is_file() and f.suffix in {".js", ".css"}:
            h.update(f.relative_to(WEB_DIR).as_posix().encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


def _page(name: str, version: str) -> str:
    """An HTML page with its /static/ script and style addresses tagged with the asset version, so browsers
    fetch the new code right after a deploy instead of reusing a cached older copy."""
    html = (WEB_DIR / name).read_text(encoding="utf-8")
    for ext in (".js", ".css"):
        html = html.replace(ext + '"', f'{ext}?v={version}"')
    return html


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            init_db()
            with session_scope() as db:
                ensure_admin_user(db)
        except Exception:  # noqa: BLE001  (another worker may be creating tables at the same time)
            log.warning("Database init at startup skipped", exc_info=True)
        if settings.secret_key == "change-me-in-production" or len(settings.secret_key) < 32:
            log.warning("SECRET_KEY is missing or short: set a random value of at least 32 characters")
        if not settings.webhook_token:
            log.warning("DOGRAH_WEBHOOK_TOKEN is not set: the Dograh webhook endpoint will reject all calls")
        housekeeping = asyncio.create_task(run_periodically())
        try:
            yield
        finally:
            housekeeping.cancel()

    app = FastAPI(title="OctaveBroadcast", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None,
                  lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/admin") or request.url.path.startswith("/api/"):
            response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/media/"):
            response.headers.setdefault("Cache-Control", "public, max-age=86400")
            response.headers.setdefault("Access-Control-Allow-Origin", "*")
        return response

    app.include_router(auth.router)
    app.include_router(avatars.router)
    app.include_router(plays.router)
    app.include_router(scripts.router)
    app.include_router(ads.router)
    app.include_router(ads.public_router)
    app.include_router(intro.router)
    app.include_router(users.router)
    app.include_router(workspaces.router)
    app.include_router(runs.admin_router)
    app.include_router(runs.public_router)
    app.include_router(runs.webhook_router)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)
        return {"ok": True}

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/admin/")

    @app.get("/admin", include_in_schema=False)
    def admin_redirect():
        return RedirectResponse("/admin/")

    version = _asset_version()
    admin_html = _page("admin/index.html", version)
    talk_html = _page("talk/index.html", version)

    @app.get("/admin/", include_in_schema=False)
    def admin_index():
        return HTMLResponse(admin_html, headers={"Cache-Control": "no-cache"})

    @app.get("/t/{slug}", include_in_schema=False)
    def talk_page(slug: str):
        return HTMLResponse(talk_html, headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": "frame-ancestors 'self'",
        })

    @app.get("/embed/{slug}", include_in_schema=False)
    def embed_page(slug: str, db: Session = Depends(get_db)):
        """The talk page for iframes on the websites listed in the play's embed settings."""
        play = db.query(Play).filter(Play.slug == slug.lower()).first()
        origins = " ".join(o for o in (play.embed_origins if play else "").split("\n") if o)
        return HTMLResponse(talk_html, headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": f"frame-ancestors 'self' {origins}".strip(),
        })

    app.mount("/static", NoCacheStaticFiles(directory=WEB_DIR), name="static")
    app.mount("/media/avatars", StaticFiles(directory=settings.avatars_dir, check_dir=False), name="avatars")
    app.mount("/media/ads", StaticFiles(directory=settings.ads_dir, check_dir=False), name="ads")
    app.mount("/media/intros", StaticFiles(directory=settings.intros_dir, check_dir=False), name="intros")
    return app


class NoCacheStaticFiles(StaticFiles):
    """The app's own scripts and styles: browsers must check for a newer version on every page load.

    Without this, browsers keep using a cached copy for a while after a deploy (the files carry no caching
    instructions), so viewers can run old code against new avatar packs. The check is cheap: unchanged files
    answer 304 Not Modified.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = create_app()
