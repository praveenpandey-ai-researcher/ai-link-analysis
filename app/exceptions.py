class AppError(Exception):
    """Base class for errors that are returned to API clients."""

    status_code = 500
    code = "internal_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
        self.details: list[str] = []


class InvalidURLError(AppError):
    status_code = 422
    code = "invalid_url"


class BlockedAddressError(AppError):
    status_code = 400
    code = "blocked_address"


class SiteUnreachableError(AppError):
    status_code = 502
    code = "site_unreachable"


class UpstreamStatusError(SiteUnreachableError):
    code = "site_error_status"


class SiteBlockedError(SiteUnreachableError):
    code = "site_blocked"


class FetchTimeoutError(AppError):
    status_code = 504
    code = "site_timeout"


class UnsupportedContentError(AppError):
    status_code = 422
    code = "unsupported_content"


class EmptyPageError(AppError):
    status_code = 422
    code = "empty_page"


class LLMUnavailableError(AppError):
    status_code = 503
    code = "llm_unavailable"
