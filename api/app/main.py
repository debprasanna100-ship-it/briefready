from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from . import analysis, provider
from .schemas import AnalysisRequest, AnalysisResponse, ErrorResponse

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def error(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(code=code, message=message)
    return JSONResponse(status_code=status, content=body.model_dump(exclude_none=True))


async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # Do not echo client text or unexpected fields in validation errors.
    first = exc.errors()[0]
    messages = {
        "text": "Enter 1 to 10,000 characters including non-whitespace text.",
        "mode": "Choose auto, website or general.",
    }
    message = messages.get(
        first["loc"][-1], "Send a JSON object with text and optional mode only."
    )
    return error(422, "invalid_request", message)


async def health() -> dict[str, Literal["ok"]]:
    return {"status": "ok"}


async def analyze(request: AnalysisRequest, http: Request) -> AnalysisResponse | JSONResponse:
    try:
        result = await analysis.run(request, http.client.host if http.client else 'unknown')
        response = AnalysisResponse.model_validate(result)
    except provider.TooLarge:
        return error(422, "provider_size", "The full request exceeds current capacity. Please shorten it.")
    except provider.RateLimited as exc:
        body = ErrorResponse(code="rate_limited", message="Too many requests. Please retry later.",
                             retry_after_seconds=exc.seconds)
        headers = {"Retry-After": str(exc.seconds)} if exc.seconds is not None else {}
        return JSONResponse(status_code=429, content=body.model_dump(exclude_none=True), headers=headers)
    except TimeoutError:
        return error(504, "analysis_timeout", "Analysis timed out. Please retry.")
    except provider.AnalysisUnavailable:
        return error(503, "analysis_unavailable", "Analysis is unavailable. Please try again later.")
    except analysis.InvalidAnalysis as exc:
        if exc.seconds:
            body = ErrorResponse(code="invalid_analysis", retry_after_seconds=exc.seconds,
                                 message=f"The analysis could not be verified. Try again in {exc.seconds} seconds.")
            return JSONResponse(status_code=502, content=body.model_dump(),
                                headers={"Retry-After": str(exc.seconds)})
        return error(502, "invalid_analysis", "The analysis could not be verified. Please retry.")
    except (ValidationError, provider.Incomplete):
        return error(502, "invalid_analysis", "The analysis could not be verified. Please retry.")

    expected = response.detected_type if request.mode == "auto" else request.mode
    if response.effective_type != expected:
        return error(502, "invalid_analysis", "The analysis used the wrong project type. Please retry.")
    return response


def create_app(*, staging=False):
    options = {"openapi_url": None} if staging else {}
    api = FastAPI(title="BriefReady API", **options)
    api.add_exception_handler(RequestValidationError, invalid_request)
    api.get("/api/health")(health)
    api.post(
        "/api/analyze",
        response_model=AnalysisResponse,
        responses={status: {"model": ErrorResponse} for status in (422, 429, 502, 503, 504)},
    )(analyze)
    return api


app = create_app()
