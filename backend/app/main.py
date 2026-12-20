import hmac
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import settings
from app.core.errors import (
    AppException,
    app_exception_handler,
    generic_exception_handler,
    http_exception_handler,
    make_problem_response,
    validation_exception_handler,
)
from app.core.logging import logger, setup_logging
from app.db.base import Base
from app.db.session import engine


_HEALTH_PATHS = {"/healthz", "/readyz", "/api/v1/healthz", "/api/v1/readyz"}


class OriginSecretMiddleware(BaseHTTPMiddleware):
    """Reject requests that did not come through the trusted proxy (see ORIGIN_SECRET)."""

    async def dispatch(self, request: Request, call_next):
        expected = settings.ORIGIN_SECRET
        if expected and request.url.path not in _HEALTH_PATHS:
            supplied = request.headers.get("X-Origin-Secret", "")
            if not hmac.compare_digest(supplied.encode(), expected.encode()):
                return make_problem_response(
                    status=403,
                    title="Forbidden",
                    detail="Requests must come through the application's proxy",
                    code="FORBIDDEN",
                )
        return await call_next(request)


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = req_id

        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        # Security headers
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging(settings.LOG_LEVEL)
    logger.info("application_startup", environment=settings.ENVIRONMENT)

    # In local SQLite development or fresh start, automatically ensure tables exist
    if settings.DATABASE_URL.startswith("sqlite"):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            logger.info("database_tables_created", dialect="sqlite")

    yield

    logger.info("application_shutdown")
    await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="DocChat RAG API",
        version="0.1.0",
        description="Multi-tenant 'chat with your PDFs' with hybrid retrieval, verifiable citations, and eval harness",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Retry-After", "X-RateLimit-Remaining"],
    )

    # Custom Middleware (the last added runs first)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(OriginSecretMiddleware)

    # Exception Handlers (RFC 7807)
    app.add_exception_handler(AppException, app_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, generic_exception_handler)

    # Routers
    app.include_router(api_v1_router)

    # Top-level health check probes for cloud load balancers & orchestrators
    @app.get("/healthz", tags=["system"], include_in_schema=False)
    async def root_healthz():
        return {"status": "ok"}

    @app.get("/readyz", tags=["system"], include_in_schema=False)
    async def root_readyz():
        from app.api.v1.system import readyz
        return await readyz()

    return app


app = create_app()
