from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .auth.admin_routes import router as user_admin_router
from .auth.middleware import AuthenticationMiddleware
from .auth.routes import router as auth_router
from .config import load_config
from .models import Queue
from .request_security import RequestSecurityMiddleware
from .settings.routes import router as settings_router
from .tickets.corrections import router as corrections_router
from .tickets.json_import import router as json_import_router
from .tickets.public import router as public_router
from .tickets.queue_view import router as queue_view_router
from .tickets.replies import router as replies_router
from .tickets.reporting import router as reporting_router
from .tickets.routing_admin import router as routing_admin_router
from .tickets.status import router as status_router
from .web import get_session_factory

application_config = load_config()
app = FastAPI()
app.add_middleware(AuthenticationMiddleware)
app.add_middleware(
    RequestSecurityMiddleware,
    max_body_bytes=application_config.security.max_request_body_bytes,
    hsts=application_config.security.enable_hsts,
    trusted_proxy_ips=application_config.security.trusted_proxy_ips,
)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "static")),
    name="static",
)
app.include_router(auth_router)
app.include_router(user_admin_router)
app.include_router(public_router)
app.include_router(json_import_router)
app.include_router(queue_view_router)
app.include_router(corrections_router)
app.include_router(status_router)
app.include_router(replies_router)
app.include_router(reporting_router)
app.include_router(routing_admin_router)
app.include_router(settings_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def readiness() -> dict[str, str]:
    """Report readiness only when the application database is queryable."""

    try:
        with get_session_factory()() as session:
            session.execute(select(Queue.id).limit(1))
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503,
            detail="application database is not ready",
        ) from exc
    return {"status": "ready", "database": "ok"}
