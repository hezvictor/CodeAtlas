import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from .config import get_settings, validate_embedding_dimension
from .db import engine
from .logging_config import configure_logging, request_id
from .routers.auth import router as auth_router
from .routers.conversations import router as conversations_router
from .routers.dashboard import router as dashboard_router
from .routers.knowledge_documents import router as knowledge_documents_router
from .routers.model_configs import router as model_configs_router
from .routers.problem_files import router as problem_files_router
from .routers.problem_shares import router as problem_shares_router
from .routers.problems import router as problems_router
from .routers.submissions import router as submissions_router
from .routers.temporary_files import router as temporary_files_router
from .routers.tool_actions import router as tool_actions_router
from .routers.users import router as users_router

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


def _frontend_origins() -> list[str]:
    """Allow the configured frontend plus the localhost/127.0.0.1 alias.

    Developers commonly open the same dev server as either name; CORS must not
    depend on which spelling was used in the browser address bar.
    """
    origins = {settings.frontend_url.rstrip("/")}
    for origin in list(origins):
        if "://localhost:" in origin:
            origins.add(origin.replace("://localhost:", "://127.0.0.1:", 1))
        elif "://127.0.0.1:" in origin:
            origins.add(origin.replace("://127.0.0.1:", "://localhost:", 1))
        if "://localhost:" in origin or "://127.0.0.1:" in origin:
            origins.add(origin.replace("://localhost:", "://[::1]:", 1).replace("://127.0.0.1:", "://[::1]:", 1))
    return sorted(origins)


async def _validate_embedding_database() -> None:
    query = text(
        """
        SELECT format_type(a.atttypid, a.atttypmod)
        FROM pg_attribute AS a
        JOIN pg_class AS c ON c.oid = a.attrelid
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = 'document_chunks'
          AND a.attname = 'embedding' AND NOT a.attisdropped
        """
    )
    async with engine.connect() as connection:
        database_type = await connection.scalar(query)
    if not database_type:
        raise RuntimeError("Database embedding column document_chunks.embedding was not found")
    validate_embedding_dimension(settings.embedding_dimensions, str(database_type))


@asynccontextmanager
async def lifespan(application: FastAPI):
    from .chat_runtime.infrastructure import RuntimeResources
    await _validate_embedding_database()
    runtime = RuntimeResources()
    application.state.runtime = runtime
    logger.info("CodeAtlas backend starting in %s environment", settings.app_env)
    try:
        await runtime.open()
        yield
    finally:
        await runtime.close()
        logger.info("CodeAtlas backend stopped")


app = FastAPI(title="CodeAtlas API", version="0.1.0", lifespan=lifespan)

@app.exception_handler(HTTPException)
async def http_error_handler(_: Request, exc: HTTPException):
    if isinstance(exc.detail, dict):
        return JSONResponse(status_code=exc.status_code, content={"code": exc.detail.get("code", "REQUEST_FAILED"), "message": exc.detail.get("message", "请求失败"), "details": jsonable_encoder(exc.detail)})
    code = "INVALID_CREDENTIALS" if exc.status_code == 401 and "password" in str(exc.detail).lower() else "REQUEST_FAILED"
    return JSONResponse(status_code=exc.status_code, content={"code": code, "message": str(exc.detail), "details": {}})

@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError):
    # Pydantic embeds live exception objects in error "ctx" values (for example when a model
    # validator raises ValueError), which json.dumps cannot serialize. Encode them so a
    # validation failure still returns 422 instead of crashing into a 500.
    details = jsonable_encoder(exc.errors(), custom_encoder={Exception: str})
    return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "message": "请求参数不合法", "details": details})


@app.middleware("http")
async def request_logging(request, call_next):
    token = request_id.set(request.headers.get("X-Request-ID", str(uuid.uuid4())))
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id.get()
        return response
    finally:
        request_id.reset(token)


app.add_middleware(CORSMiddleware, allow_origins=_frontend_origins(), allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if settings.app_env.lower() in {"prod", "production"}:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response

app.include_router(auth_router, prefix="/api/v1")
app.include_router(conversations_router, prefix="/api/v1")
app.include_router(temporary_files_router, prefix="/api/v1")
app.include_router(users_router, prefix="/api/v1")
app.include_router(knowledge_documents_router, prefix="/api/v1")
app.include_router(model_configs_router, prefix="/api/v1")
app.include_router(problems_router, prefix="/api/v1")
app.include_router(problem_files_router, prefix="/api/v1")
app.include_router(problem_shares_router, prefix="/api/v1")
app.include_router(submissions_router, prefix="/api/v1")
app.include_router(tool_actions_router, prefix="/api/v1")
app.include_router(dashboard_router, prefix="/api/v1")


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "codeatlas-backend"}


@app.get("/api/v1/health", tags=["system"])
async def api_health() -> dict[str, str]:
    return {"status": "ok", "service": "codeatlas-api"}


@app.get("/ready", tags=["system"])
async def ready() -> dict[str, str]:
    from sqlalchemy import text
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    return {"status": "ready", "service": "codeatlas-backend"}
