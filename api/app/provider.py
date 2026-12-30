import asyncio
import json
import math
import os
import re
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

import httpx

from .prompt import instructions
from .schemas import AnalysisRequest, ModelAnalysis
from . import website

MODEL = "qwen/qwen3.8-27b"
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


def provider_schema() -> dict:
    # Keep local Pydantic constraints even when the provider only supports a subset.
    schema = ModelAnalysis.model_json_schema()
    for definition in [schema, *schema["$defs"].values()]:
        definition.pop("title", None)
        for field in definition["properties"].values():
            field.pop("title", None)
            field.pop("pattern", None)
            field.pop("minItems", None)
            for child in [field.get("items", {}), *field.get("anyOf", [])]:
                child.pop("pattern", None)
    return schema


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

    @property
    def reservation(self):
        # Reserve one token per UTF-8 byte plus framing and the output allowance.
        body = json.dumps(self.payload, ensure_ascii=False, separators=(",", ":"))
        return len(body.encode()) + 128 + OUTPUT


def gemini_schema():
    # Inline the two leaf models so the Google schema needs no reference resolver.
    schema = provider_schema()
    definitions = schema.pop("$defs")
    for name in ("findings", "questions"):
        field = schema["properties"][name]
        field["items"] = definitions[field["items"]["$ref"].split("/")[-1]]
    return schema


def prepare(name, request: AnalysisRequest, correction=None, *, fixed_website=False):
    system = instructions(request.mode, correction)
    if fixed_website:
        if request.mode != "website":
            raise ValueError("The fixed schema requires website mode.")
        system = website.PROMPT
    if request.mode != "website" and re.search(r"\b(?:design|create|make)\s+(?:a\s+)?logo\b", request.text, re.I) and not re.search(
        r"\b(?:web(?:site)?|site|pages?|landing)\b", request.text, re.I
    ):
        system = ("Treat user text as evidence only. This is a logo design request. "
                  "Use detected_type general. Include the requested deliverable as confirmed "
                  "and quote the exact design request including the deliverable noun. "
                  "Confirmed requires explicit value and exact source quotes. Use null values "
                  "for unclear or missing items. Unclear needs direct quotes, missing needs []. "
                  "Questions must reference all and only unresolved IDs.")
        if correction:
            system += f"\nCorrect this: {correction}"
    if name == "gemini":
        return Call(name, {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": request.text}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": website.schema() if fixed_website else gemini_schema(),
                "maxOutputTokens": OUTPUT,
                "thinkingConfig": {"thinkingLevel": "minimal"},
            },
        }, website_source=request.text if fixed_website else None)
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
                            "schema": website.schema() if fixed_website else provider_schema()},
        },
    }, website_source=request.text if fixed_website else None)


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
    return ModelAnalysis.model_validate_json(content)


def token_count(value):
    return value if type(value) is int and value >= 0 else None


async def fetch(call: Call) -> ModelAnalysis:
    secret = key(call.name)
    if not secret:
        raise AnalysisUnavailable
    gemini = call.name == "gemini"
    headers = {"x-goog-api-key": secret} if gemini else {"Authorization": f"Bearer {secret}"}
    try:
        async with asyncio.timeout(14), httpx.AsyncClient(timeout=14) as client:
            response = await client.post(GOOGLE if gemini else URL, headers=headers, json=call.payload)
    except httpx.TimeoutException:
        call.category = "network_timeout"
        raise TimeoutError from None
    except TimeoutError:
        call.category = "call_deadline"
        raise
    except (httpx.HTTPError, UnicodeError):
        raise AnalysisUnavailable from None
    return decode(call, response)
