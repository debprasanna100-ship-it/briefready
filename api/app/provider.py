import asyncio
import json
import math
import os
import re
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

import httpx

from . import general, hybrid, website
from .prompt import instructions
from .schemas import AnalysisRequest, ModelAnalysis

MODEL = "qwen/qwen3.8-27b"
XKIRO_MODEL = "qwen/qwen3.8-max:free"
XKIRO_URL = "https://api.xkiro.com/v1/chat/completions"
HELIUM = "gemini-helium"
URL = "https://api.groq.com/openai/v1/chat/completions"
GOOGLE = f"https://generativelanguage.googleapis.com/v1beta/models/{HELIUM}:generateContent"
OUTPUT = 768


class AnalysisUnavailable(Exception):
    pass


class Temporary(AnalysisUnavailable):
    pass


class TooLarge(Exception):
    pass


class Incomplete(Exception):
    pass


class RateLimited(Exception):
    def __init__(self, seconds=None):
        self.seconds = seconds


class Throttled(RateLimited):
    pass


def provider_schema(*, general_only=False) -> dict:
    # Keep local Pydantic constraints even when the provider only supports a subset.
    return hybrid.hybrid_schema(general_only=general_only)


@dataclass
class Call:
    name: str
    payload: dict = field(repr=False)
    used: int | None = None
    status: int | None = None
    finish: str | None = None
    completion: int | None = None
    thoughts: int | None = None
    category: str | None = None
    response_bytes: int | None = None
    reported_model: str | None = None
    website_source: str | None = field(default=None, repr=False)
    is_hybrid: bool = False

    @property
    def reservation(self):
        # Reserve one token per UTF-8 byte plus framing and the output allowance.
        body = json.dumps(self.payload, ensure_ascii=False, separators=(",", ":"))
        return len(body.encode()) + 128 + OUTPUT


def gemini_schema(*, general_only=False):
    # Inline the leaf models so the Google schema needs no reference resolver.
    return hybrid.gemini_hybrid_schema(general_only=general_only)


def xkiro_enabled():
    return ((os.getenv("BR_PRIMARY_PROVIDER") == "xkiro" or os.getenv("BR_LOCAL_DEV") == "1")
            and os.getenv("BR_XKIRO_ENABLED") == "1"
            and os.getenv("XKIRO_MODEL") == XKIRO_MODEL and bool(key("xkiro")))


def primary() -> str:
    """Resolve trusted server settings only. There is no implicit provider."""
    name = os.getenv("BR_PRIMARY_PROVIDER")
    if name not in ("xkiro", "groq") or os.getenv("BR_GEMINI_VERIFIED", "0") != "0":
        raise AnalysisUnavailable
    if name == "xkiro" and not xkiro_enabled():
        raise AnalysisUnavailable
    if name == "groq" and os.getenv("GROQ_MODEL", MODEL) != MODEL:
        raise AnalysisUnavailable
    secret = key(name)
    if not secret or not secret.isascii() or not secret.isprintable() or " " in secret:
        raise AnalysisUnavailable
    return name


def prepare(name, request: AnalysisRequest, correction=None, *, fixed_website=False, observations=None):
    if name not in ("groq", "gemini", "xkiro"):
        raise AnalysisUnavailable
    if name == "xkiro" and (not xkiro_enabled() or fixed_website or correction is not None):
        raise AnalysisUnavailable
    is_hybrid = not fixed_website
    logo = request.mode != "website" and general.logo_request(request.text)
    general_only = request.mode == "general" or logo
    system = instructions(request.mode, correction)
    if fixed_website:
        if request.mode != "website":
            raise ValueError("The fixed schema requires website mode.")
        system = website.PROMPT
    elif logo:
        system = general.instructions(True)
        if correction:
            system += f"\nCorrect this: {correction}"
    else:
        system = hybrid.build_instructions(request.mode, observations, correction)
    if name == "xkiro":
        # Qwen JSON mode is advisory. Include the contract in the prompt and
        # apply the identical strict candidate parser after generation.
        schema = json.dumps(provider_schema(general_only=general_only), separators=(",", ":"))
        return Call(name, {
            "model": XKIRO_MODEL, "max_tokens": OUTPUT, "stream": False,
            "messages": [
                {"role": "system", "content": system + "\nReturn only JSON matching this schema: " + schema},
                {"role": "user", "content": request.text},
            ],
            "response_format": {"type": "json_object"},
        }, is_hybrid=True)
    if name == "gemini":
        return Call(name, {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": request.text}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": website.schema() if fixed_website else gemini_schema(general_only=general_only),
                "maxOutputTokens": OUTPUT,
                "thinkingConfig": {"thinkingLevel": "minimal"},
            },
        }, website_source=request.text if fixed_website else None, is_hybrid=is_hybrid)
    return Call(name, {
        "model": MODEL, "reasoning_effort": "none", "temperature": 0,
        "max_completion_tokens": OUTPUT,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": request.text},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "briefready", "strict": True,
                            "schema": website.schema() if fixed_website else provider_schema(general_only=general_only)},
        },
    }, website_source=request.text if fixed_website else None, is_hybrid=is_hybrid)


def key(name):
    return os.getenv(name.upper() + "_API_KEY", "").strip()


def retry_delay(headers):
    value = headers.get("retry-after", "").strip()
    if re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]+)?", value):
        return math.ceil(float(value))
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo:
            return max(0, math.ceil(date.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


def decode(call, response):
    call.status = response.status_code
    call.response_bytes = len(response.content)
    if call.status != 200:
        # Never log provider error bodies, which can echo prompts or credentials.
        call.category = "http_error"
        if call.name == "gemini":
            try:
                code = response.json()["error"]["status"]
                if code in ("INVALID_ARGUMENT", "RESOURCE_EXHAUSTED", "UNAVAILABLE",
                            "INTERNAL", "PERMISSION_DENIED", "NOT_FOUND", "DEADLINE_EXCEEDED"):
                    call.category = code
            except (ValueError, KeyError, TypeError):
                pass
    if response.status_code == 429:
        if call.name == "xkiro":
            code = response.headers.get("x-error-code")
            if not code:
                try:
                    code = response.json()["error"]["code"]
                except (KeyError, TypeError, ValueError):
                    code = None
            delay = retry_delay(response.headers)
            if code == "free_token_quota_exceeded":
                delay = max(delay or 0, math.ceil(86400 - time.time() % 86400))
                call.category = "free_token_quota_exceeded"
            elif response.headers.get("x-should-retry", "").lower() == "false" and not delay:
                raise AnalysisUnavailable
            raise Throttled(delay)
        detail = response.text.lower()
        if "request too large" in detail or "reduce your message" in detail:
            raise TooLarge
        if any(word in detail for word in ("insufficient_quota", "billing", "limit: 0", "per day",
                                           "daily limit", "perday", "quota exceeded permanently")):
            raise AnalysisUnavailable
        raise Throttled(retry_delay(response.headers))
    if response.status_code == 504:
        raise TimeoutError
    if response.status_code in (500, 502, 503):
        raise Temporary
    if response.status_code == 413:
        raise TooLarge
    if response.status_code != 200:
        raise AnalysisUnavailable
    try:
        data = response.json()
        if ((call.name == "xkiro" and data.get("model") != XKIRO_MODEL)
                or (call.name == "groq" and data.get("model", MODEL) != MODEL)):
            call.category = "model_mismatch"
            raise AnalysisUnavailable
        if call.name == "gemini":
            version = data.get("modelVersion")
            if version in (HELIUM, "gemini-3.5-flash", "gemini-3.6-flash"):
                call.reported_model = version
            usage = data.get("usageMetadata", {})
            call.used = token_count(usage.get("totalTokenCount"))
            if data.get("promptFeedback", {}).get("blockReason"):
                raise AnalysisUnavailable
            candidate = data["candidates"][0]
            reason = candidate.get("finishReason")
            call.finish = reason if reason in ("STOP", "MAX_TOKENS", "SAFETY", "RECITATION") else "unknown"
            call.thoughts = token_count(usage.get("thoughtsTokenCount"))
            if candidate.get("finishReason") != "STOP":
                raise Incomplete
            parts = candidate["content"]["parts"]
            content = "".join(p["text"] for p in parts if not p.get("thought"))
            completion = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
        else:
            usage = data.get("usage", {})
            call.used = token_count(usage.get("total_tokens"))
            candidate = data["choices"][0]
            reason = candidate.get("finish_reason")
            call.finish = reason if reason in ("stop", "length", "content_filter") else "unknown"
            if candidate.get("finish_reason") != "stop" or candidate["message"].get("refusal"):
                raise Incomplete
            content = candidate["message"]["content"]
            completion = usage.get("completion_tokens", 0)
        call.completion = token_count(completion)
        if completion > OUTPUT or not isinstance(content, str) or len(content.encode()) > 65536:
            raise Incomplete
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise Incomplete from None
    if call.website_source is not None:
        return website.adapt(call.website_source, website.parse(content))
    if call.is_hybrid:
        return hybrid.parse_candidate(content)
    return ModelAnalysis.model_validate_json(content)


def token_count(value):
    return value if type(value) is int and value >= 0 else None


async def fetch(call: Call) -> ModelAnalysis:
    endpoints = {"groq": URL, "gemini": GOOGLE, "xkiro": XKIRO_URL}
    if call.name not in endpoints:
        raise AnalysisUnavailable
    if call.name == "groq" and (call.payload.get("model") != MODEL or "models" in call.payload):
        raise AnalysisUnavailable
    if call.name == "xkiro" and (not xkiro_enabled() or call.payload.get("model") != XKIRO_MODEL
                                or not call.is_hybrid or "models" in call.payload):
        raise AnalysisUnavailable
    secret = key(call.name)
    if not secret:
        raise AnalysisUnavailable
    gemini = call.name == "gemini"
    headers = {"x-goog-api-key": secret} if gemini else {"Authorization": f"Bearer {secret}"}
    try:
        async with asyncio.timeout(14), httpx.AsyncClient(timeout=14) as client:
            response = await client.post(endpoints[call.name], headers=headers, json=call.payload)
    except httpx.TimeoutException:
        call.category = "network_timeout"
        raise TimeoutError from None
    except TimeoutError:
        call.category = "call_deadline"
        raise
    except (httpx.HTTPError, UnicodeError):
        raise AnalysisUnavailable from None
    return decode(call, response)
