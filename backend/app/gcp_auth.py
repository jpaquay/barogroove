"""Shared thread-safe GCP Application Default Credentials (ADC) token cache.

Provides a 50-minute TTL token cache for Google Cloud APIs (Weather API, Vertex AI,
etc.) with:
  - Thread-safe access via ``threading.Lock``
  - Async non-blocking wrappers via ``asyncio.to_thread``
  - Automatic test-monkeypatch awareness (tracks ``id(google.auth.default)`` so
    monkeypatching ``google.auth.default`` in pytest invalidates any cached token)
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Sequence
from typing import Any, Final

logger = logging.getLogger(__name__)

__all__ = [
    "TOKEN_TTL_SECONDS",
    "DEFAULT_SCOPES",
    "get_gcp_adc_token",
    "get_gcp_adc_token_async",
    "get_gcp_adc_headers",
    "get_gcp_adc_headers_async",
    "reset_gcp_token_cache",
]

#: 50 minutes (Google OAuth access tokens live 60 min; refresh 10 min early).
TOKEN_TTL_SECONDS: Final[float] = 50 * 60.0
_FAIL_BACKOFF_SECONDS: Final[float] = 15.0
DEFAULT_SCOPES: Final[tuple[str, ...]] = ("https://www.googleapis.com/auth/cloud-platform",)

_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, Any] = {
    "token": None,
    "project": "",
    "scopes": None,
    "ts": 0.0,
    "failed_ts": 0.0,
    "auth_fn_id": None,
}


def reset_gcp_token_cache() -> None:
    """Clear the cached ADC token (primarily for unit tests)."""
    with _TOKEN_LOCK:
        _TOKEN_CACHE["token"] = None
        _TOKEN_CACHE["project"] = ""
        _TOKEN_CACHE["scopes"] = None
        _TOKEN_CACHE["ts"] = 0.0
        _TOKEN_CACHE["failed_ts"] = 0.0
        _TOKEN_CACHE["auth_fn_id"] = None


def _import_google_auth() -> Any | None:
    """Lazily import ``google.auth`` so module import never pulls in Google Cloud SDKs."""
    try:
        import google.auth

        return google.auth
    except Exception as exc:  # noqa: BLE001
        logger.debug("google.auth unavailable: %s", exc)
        return None


def _import_google_auth_request_cls() -> Any:
    """Lazily import ``google.auth.transport.requests.Request`` only when refreshing a token."""
    import google.auth.transport.requests

    return google.auth.transport.requests.Request


def get_gcp_adc_token(
    *,
    scopes: Sequence[str] = DEFAULT_SCOPES,
    ttl_seconds: float = TOKEN_TTL_SECONDS,
) -> tuple[str | None, str]:
    """Return ``(access_token, detected_project)`` using a 50-min thread-safe cache.

    Never raises; returns ``(None, "")`` when ADC credentials are unavailable.
    """
    scope_key = tuple(scopes)
    now = time.monotonic()

    google_auth = _import_google_auth()
    if google_auth is None:
        return None, ""

    current_auth_fn_id = id(google_auth.default)

    with _TOKEN_LOCK:
        cached_tok = _TOKEN_CACHE["token"]
        cached_proj = str(_TOKEN_CACHE["project"] or "")
        cached_ts = float(_TOKEN_CACHE["ts"] or 0.0)
        cached_fn_id = _TOKEN_CACHE["auth_fn_id"]
        cached_scopes = _TOKEN_CACHE["scopes"]
        same_fn = cached_fn_id == current_auth_fn_id

        if cached_tok and same_fn and cached_scopes == scope_key and (now - cached_ts < ttl_seconds):
            return str(cached_tok), cached_proj

        failed_ts = float(_TOKEN_CACHE["failed_ts"] or 0.0)
        if same_fn and cached_scopes == scope_key and failed_ts and (now - failed_ts < _FAIL_BACKOFF_SECONDS):
            return (str(cached_tok), cached_proj) if cached_tok else (None, "")

    try:
        creds, project = google_auth.default(scopes=list(scope_key))
        if creds is None:
            raise RuntimeError("google.auth.default returned None credentials")
        if not getattr(creds, "valid", False) or not getattr(creds, "token", None):
            request_cls = _import_google_auth_request_cls()
            req = request_cls()
            creds.refresh(req)
        tok = str(getattr(creds, "token", "") or "").strip()
        if not tok:
            raise RuntimeError("ADC credentials produced an empty token")
        detected_project = str(project or "").strip()
        with _TOKEN_LOCK:
            _TOKEN_CACHE["token"] = tok
            _TOKEN_CACHE["project"] = detected_project
            _TOKEN_CACHE["scopes"] = scope_key
            _TOKEN_CACHE["ts"] = now
            _TOKEN_CACHE["failed_ts"] = 0.0
            _TOKEN_CACHE["auth_fn_id"] = current_auth_fn_id
        return tok, detected_project
    except Exception as exc:  # noqa: BLE001
        logger.debug("GCP ADC token acquisition failed: %s", exc)
        with _TOKEN_LOCK:
            _TOKEN_CACHE["failed_ts"] = now
            _TOKEN_CACHE["scopes"] = scope_key
            _TOKEN_CACHE["auth_fn_id"] = current_auth_fn_id
        return None, ""


async def get_gcp_adc_token_async(
    *,
    scopes: Sequence[str] = DEFAULT_SCOPES,
    ttl_seconds: float = TOKEN_TTL_SECONDS,
) -> tuple[str | None, str]:
    """Async wrapper for :func:`get_gcp_adc_token` offloaded via ``asyncio.to_thread``."""
    return await asyncio.to_thread(get_gcp_adc_token, scopes=scopes, ttl_seconds=ttl_seconds)


def get_gcp_adc_headers(
    project_id: str | None = None,
    *,
    scopes: Sequence[str] = DEFAULT_SCOPES,
) -> dict[str, str] | None:
    """Build ``Authorization`` + optional ``X-Goog-User-Project`` headers from cached ADC."""
    token, detected_project = get_gcp_adc_token(scopes=scopes)
    if not token:
        return None
    quota_project = (project_id or "").strip() or detected_project
    headers = {"Authorization": f"Bearer {token}"}
    if quota_project:
        headers["X-Goog-User-Project"] = quota_project
    return headers


async def get_gcp_adc_headers_async(
    project_id: str | None = None,
    *,
    scopes: Sequence[str] = DEFAULT_SCOPES,
) -> dict[str, str] | None:
    """Async wrapper for :func:`get_gcp_adc_headers` offloaded via ``asyncio.to_thread``."""
    return await asyncio.to_thread(get_gcp_adc_headers, project_id, scopes=scopes)
