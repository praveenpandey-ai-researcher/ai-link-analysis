import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Body, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, get_settings
from app.exceptions import AppError
from app.logging_config import configure_logging, request_id_var
from app.schemas import ErrorDetail, ErrorResponse, LinkAnalysisRequest, LinkAnalysisResponse
from app.services.analysis_service import LinkAnalysisService
from app.services.llm_service import LLMService
from app.services.website_extractor import WebsiteExtractor
from app.utils.cache import TTLCache
from app.utils.http_client import build_http_client

logger = logging.getLogger("app")

REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

DESCRIPTION = """
Analyses a public website and returns five sections of business insight:
competitor comparison, target search queries, SEO improvements, top services and
target audience.

The service fetches the page (plus up to three key internal pages), strips it down to
meaningful content and asks an LLM for a schema-constrained JSON analysis, which is
validated before it is returned.

* Only public http(s) addresses are fetched; private and internal networks are refused.
* Competitors are labelled `ai_suggested` unless they are named on the website itself.
* Search volumes are never invented; none are returned.
"""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    http_client = build_http_client(
        user_agent=settings.fetch_user_agent, timeout_seconds=settings.fetch_timeout_seconds
    )
    llm = LLMService.from_settings(settings)
    app.state.analysis_service = LinkAnalysisService(
        settings=settings,
        extractor=WebsiteExtractor(http_client, settings),
        llm=llm,
        cache=TTLCache(settings.cache_ttl_seconds, settings.cache_max_entries),
    )
    app.state.llm_providers = llm.configured_providers
    logger.info("service started", extra={"llm_providers": llm.configured_providers})
    try:
        yield
    finally:
        await http_client.aclose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title="Website Link Analysis API",
        version="1.0.0",
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    _register_middleware(app)
    _register_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    _register_routes(app)
    return app


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message), request_id=request_id_var.get())
    return JSONResponse(status_code=status_code, content=body.model_dump())


def _register_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if REQUEST_ID_PATTERN.match(incoming) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception:
                logger.exception("unhandled error")
                response = error_response(500, "internal_error", "An unexpected error occurred.")
            response.headers["X-Request-ID"] = request_id
            logger.info(
                "request completed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                },
            )
            return response
        finally:
            request_id_var.reset(token)


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        log = logger.warning if exc.status_code >= 500 else logger.info
        log("request failed", extra={"error_code": exc.code, "detail": exc.message})
        return error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'] if part != 'body') or 'body'}: {error['msg']}"
            for error in exc.errors()
        )
        return error_response(422, "invalid_request", problems or "Invalid request.")

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else f"http_{exc.status_code}"
        return error_response(exc.status_code, code, str(exc.detail))


def get_analysis_service(request: Request) -> LinkAnalysisService:
    service: LinkAnalysisService = request.app.state.analysis_service
    return service


def _error_doc(description: str, code: str, message: str) -> dict[str, Any]:
    return {
        "model": ErrorResponse,
        "description": description,
        "content": {
            "application/json": {
                "example": {
                    "success": False,
                    "error": {"code": code, "message": message},
                    "request_id": "3f2c9a1e8b7d4c6f",
                }
            }
        },
    }


ANALYSIS_ERRORS: dict[int | str, dict[str, Any]] = {
    400: _error_doc(
        "The URL points to a private, internal or otherwise restricted address.",
        "blocked_address",
        "The URL points to a private or restricted network address.",
    ),
    422: _error_doc(
        "The URL is invalid, or the page is not usable HTML (empty, JavaScript-only or another content type).",
        "invalid_url",
        "Only http and https URLs are supported.",
    ),
    502: _error_doc(
        "The website could not be reached, returned an error status or refused automated access.",
        "site_blocked",
        "The website refused automated access (HTTP 403).",
    ),
    503: _error_doc(
        "No LLM provider could produce a valid analysis.",
        "llm_unavailable",
        "The analysis service could not produce a valid result. Please try again shortly.",
    ),
    504: _error_doc("The website took too long to respond.", "site_timeout", "Timed out fetching https://example.com/."),
}

REQUEST_EXAMPLES: dict[str, dict[str, Any]] = {
    "python": {"summary": "Open-source project site", "value": {"url": "https://www.python.org"}},
    "saas": {"summary": "SaaS product", "value": {"url": "https://basecamp.com"}},
    "no_scheme": {"summary": "Scheme is optional", "value": {"url": "stripe.com"}},
}


def _register_routes(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    async def index() -> dict[str, str]:
        return {"service": "Website Link Analysis API", "docs": "/docs", "endpoint": "POST /link-analysis"}

    @app.get("/health", tags=["system"], summary="Service health check")
    async def health(request: Request) -> dict[str, Any]:
        providers = getattr(request.app.state, "llm_providers", [])
        return {"status": "ok", "llm_providers": providers}

    @app.post(
        "/link-analysis",
        tags=["analysis"],
        summary="Analyse a website",
        description=(
            "Fetches the website, extracts its content and returns competitor, search query, "
            "SEO, service and audience analysis. Results are cached per URL for a configurable "
            "time; `meta.cached` shows when a cached result is returned."
        ),
        response_model=LinkAnalysisResponse,
        responses=ANALYSIS_ERRORS,
    )
    async def link_analysis(
        payload: Annotated[LinkAnalysisRequest, Body(openapi_examples=REQUEST_EXAMPLES)],
        service: Annotated[LinkAnalysisService, Depends(get_analysis_service)],
    ) -> LinkAnalysisResponse:
        return await service.analyse(payload.url)


app = create_app()
