"""Optional async bridge to Sciverse's official retrieval SDK."""

from __future__ import annotations

from vestigare.config import DEFAULT_DOTENV_PATH as _PACKAGE_DOTENV_PATH

import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import os
from urllib.parse import urlparse
from pathlib import Path
import random
import re
import time
from typing import Any, Optional

from dotenv import dotenv_values

SCIVERSE_API_BASE = "https://api.sciverse.space"
SCIVERSE_DEFAULT_DOTENV_PATH = _PACKAGE_DOTENV_PATH
SCIVERSE_MAX_ATTEMPTS = 3
SCIVERSE_MAX_RETRY_WAIT_SECONDS = 10.0
# Retry transient HTTP failures, not permanent request/access errors or no matches.
SCIVERSE_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
SCIVERSE_TOOLS = frozenset(
    {
        "list_catalog",
        "search_papers",
        "semantic_search",
        "list_paper_relations",
        "read_content",
        "get_resource",
    }
)


def sciverse_result_count(value: Any) -> int:
    """Parse OpenAPI's integer or protobuf-JSON integer string without rounding."""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 0:
        raise ValueError("Sciverse response has an invalid result count")
    return value


def _retry_after_seconds(response) -> Optional[float]:
    """Read Retry-After seconds/HTTP-date or JSON retry_after seconds."""
    value = None
    headers = getattr(response, "headers", None)
    if headers is not None:
        try:
            value = headers.get("retry-after")
        except (AttributeError, TypeError):
            value = None
    if value is None and response is not None:
        try:
            body = response.json()
        except (AttributeError, TypeError, ValueError):
            body = None
        if isinstance(body, dict):
            value = body.get("retry_after")
            if value is None and isinstance(body.get("details"), dict):
                value = body["details"].get("retry_after")
    if isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            reset = parsedate_to_datetime(value)
            if reset.tzinfo is None:
                return None
            seconds = max(0.0, (reset - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0.0 else None


def sciverse_error(exc: BaseException) -> dict:
    """Keep a provider error code and status without exception text or credentials."""
    response = getattr(exc, "response", None)
    code = type(exc).__name__
    if response is not None:
        try:
            body = response.json()
        except (AttributeError, TypeError, ValueError):
            body = None
        if isinstance(body, dict):
            provider_code = body.get("code")
            if isinstance(provider_code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", provider_code):
                code = provider_code
    return {
        "code": code,
        "http_status": getattr(response, "status_code", None),
        "retry_after": _retry_after_seconds(response),
    }


def sciverse_retry_delay(exc: BaseException, attempt: int) -> Optional[float]:
    """Return a bounded wait, or ``None`` when the documented policy forbids retry."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status not in SCIVERSE_RETRYABLE_STATUS:
        return None
    seconds = _retry_after_seconds(response)
    if seconds is not None:
        # Do not shorten a server-requested wait to fit this interactive call.
        return seconds if seconds <= SCIVERSE_MAX_RETRY_WAIT_SECONDS else None
    if status == 429:
        return None  # An unknown quota window is not permission to retry early.
    return random.uniform(0.5, 1.0) * 2**attempt


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def call_with_retry(operation, *, timeout: Optional[float] = None) -> Any:
    """Await one Sciverse SDK call with the documented bounded retries.

    ``operation`` must be a zero-argument callable returning a fresh awaitable so
    every attempt sends the identical idempotent request body. ``timeout`` covers
    all attempts and waits together, not a new deadline for each attempt.
    """
    deadline = time.monotonic() + timeout if timeout is not None else None
    for attempt in range(SCIVERSE_MAX_ATTEMPTS):
        remaining = max(0.0, deadline - time.monotonic()) if deadline is not None else None
        if remaining == 0.0:
            raise TimeoutError("Sciverse call deadline exhausted")
        try:
            pending = operation()
            if remaining is None:
                return await pending
            return await asyncio.wait_for(pending, remaining)
        except Exception as exc:
            if attempt + 1 >= SCIVERSE_MAX_ATTEMPTS:
                raise
            delay = sciverse_retry_delay(exc, attempt)
            remaining = deadline - time.monotonic() if deadline is not None else None
            if delay is None or (remaining is not None and delay >= remaining):
                raise
            if remaining is None:
                await _sleep(delay)
            else:
                await asyncio.wait_for(_sleep(delay), remaining)
    raise AssertionError("unreachable")


def get_sciverse_token(dotenv_path: Optional[Path] = None) -> str:
    """Resolve TOKEN/KEY aliases, with all exported values before file values.

    Reading the file does not populate ``os.environ``: a file token must not
    override an exported key alias or persist after the file is changed.
    """
    names = ("SCIVERSE_API_TOKEN", "SCIVERSE_API_KEY")
    for name in names:
        token = os.environ.get(name)
        if token and token.strip():
            return token.strip()
    file_values = dotenv_values(dotenv_path or SCIVERSE_DEFAULT_DOTENV_PATH)
    for name in names:
        token = file_values.get(name)
        if token and token.strip():
            return token.strip()
    raise RuntimeError(
        "Sciverse requires SCIVERSE_API_TOKEN or SCIVERSE_API_KEY in the environment or root .env"
    )


def create_sciverse_client(
    *,
    token: Optional[str] = None,
    base_url: Optional[str] = None,
    dotenv_path: Optional[Path] = None,
    timeout: Optional[float] = None,
) -> Any:
    """Create the official async SDK client with Vestigare credential policy."""
    resolved_token = token.strip() if token and token.strip() else get_sciverse_token(dotenv_path)
    try:
        from sciverse import AgentToolsClient
    except ImportError as exc:
        raise RuntimeError(
            "Sciverse tools require the optional SDK; install "
            "`vestigare[sciverse]` with Python 3.10 or newer."
        ) from exc

    client_base_url = (
        base_url or os.environ.get("SCIVERSE_BASE_URL") or SCIVERSE_API_BASE
    )
    # The bearer token must not travel over plain HTTP except to a loopback host.
    parsed = urlparse(str(client_base_url))
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
    ):
        raise RuntimeError("Sciverse base URL must use HTTPS")
    options = {"timeout": timeout} if timeout is not None else {}
    return AgentToolsClient(token=resolved_token, base_url=client_base_url, **options)


async def call_sciverse(
    tool: str,
    *,
    token: Optional[str] = None,
    base_url: Optional[str] = None,
    dotenv_path: Optional[Path] = None,
    timeout: Optional[float] = None,
    **parameters: Any,
) -> Any:
    """Call one of the six official SDK tools with a short-lived async client.

    An explicit token is always passed to the SDK, preventing fallback to its
    per-user credentials file. Callers in async applications can await this
    function directly; the Click CLI owns its synchronous event-loop bridge.
    For multi-call workflows, use ``create_sciverse_client`` as an async
    context manager to reuse the SDK connection pool.
    """
    if tool not in SCIVERSE_TOOLS:
        raise ValueError(f"Unsupported Sciverse tool: {tool}")
    async with create_sciverse_client(
        token=token, base_url=base_url, dotenv_path=dotenv_path, timeout=timeout
    ) as client:
        return await getattr(client, tool)(**parameters)


__all__ = [
    "SCIVERSE_API_BASE",
    "SCIVERSE_MAX_ATTEMPTS",
    "SCIVERSE_TOOLS",
    "call_sciverse",
    "call_with_retry",
    "create_sciverse_client",
    "get_sciverse_token",
    "sciverse_error",
    "sciverse_result_count",
    "sciverse_retry_delay",
]
