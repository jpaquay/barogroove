#!/usr/bin/env python3
"""Zero-credential, read-only live-site smoke audit for BaroGroove.

Checks HTTP status codes, un-hashed JavaScript ``Cache-Control`` overrides,
baseline security headers, anonymous MCP rejection, and ``/share/*`` 404
routing against a deployed BaroGroove origin (default: ``https://bg.netdev.be``).

This CLI never reads credentials, never sends an ``Authorization`` header, and
never mutates server state.

Usage::

    uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be
    uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be --allow-microphone-self --markdown
    uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be --health-path /api/healthz --json --timeout 10
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

DEFAULT_BASE_URL = "https://bg.netdev.be"
DEFAULT_HEALTH_PATH = "/api/healthz"
DEFAULT_TIMEOUT_S = 10.0

#: Un-hashed JavaScript entrypoints and bootstrappers that must revalidate on every load.
UNHASHED_JS_PATHS: tuple[str, ...] = (
    "/nd-analytics.js",
    "/sw.js",
    "/boot.js",
    "/main.dart.js",
)

#: Minimal JSON-RPC payload sent anonymously to verify POST /mcp rejects unauthenticated callers.
MCP_PROBE_PAYLOAD: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {},
}
MCP_PROBE_HEADERS: dict[str, str] = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}

SHARE_PROBE_PATH = "/share/nonexistent-audit-probe"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Outcome of a single live-site smoke assertion."""

    name: str
    target: str
    passed: bool
    expected: str
    actual: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class AuditReport:
    """Structured result emitted by :func:`audit_live_site`."""

    base_url: str
    passed: bool
    total: int
    passed_count: int
    failed_count: int
    checks: tuple[CheckResult, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report to a JSON-compatible dictionary."""
        return {
            "base_url": self.base_url,
            "passed": self.passed,
            "summary": {
                "total": self.total,
                "passed": self.passed_count,
                "failed": self.failed_count,
            },
            "checks": [asdict(check) for check in self.checks],
        }


def _normalize_base_url(raw_url: str) -> str:
    candidate = raw_url.strip().rstrip("/")
    parts = urlsplit(candidate)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError(f"base_url must be an http(s) URL with a host, got {raw_url!r}")
    if parts.query or parts.fragment:
        raise ValueError(f"base_url must not include query parameters or fragments, got {raw_url!r}")
    return candidate


def _normalize_health_path(raw_path: str) -> str:
    candidate = raw_path.strip()
    if not candidate or not candidate.startswith("/") or candidate.startswith("//"):
        raise ValueError(f"health_path must be a relative path starting with '/', got {raw_path!r}")
    if any(ch.isspace() for ch in candidate):
        raise ValueError(f"health_path must not contain whitespace, got {raw_path!r}")
    parts = urlsplit(candidate)
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        raise ValueError(
            f"health_path must not include scheme, host, query parameters, or fragments, got {raw_path!r}"
        )
    return candidate


def _format_error(exc: Exception) -> str:
    message = str(exc).strip()
    return f"error: {type(exc).__name__}: {message}" if message else f"error: {type(exc).__name__}"


def _parse_cache_control(header_value: str) -> set[str]:
    directives: set[str] = set()
    for part in header_value.split(","):
        token = part.strip().lower()
        if not token:
            continue
        name = token.split("=", 1)[0].strip()
        if name:
            directives.add(name)
    return directives


def _parse_permissions_policy(header_value: str) -> tuple[dict[str, str], list[str]]:
    parsed: dict[str, str] = {}
    malformed: list[str] = []
    for item in header_value.split(","):
        entry = item.strip()
        if not entry:
            continue
        key, sep, allowlist = entry.partition("=")
        if sep != "=" or not key.strip():
            malformed.append(entry)
            continue
        parsed[key.strip().lower()] = allowlist.strip()
    return parsed, malformed


def _parse_csp(header_value: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for part in header_value.split(";"):
        entry = part.strip()
        if not entry:
            continue
        tokens = entry.split()
        name = tokens[0].lower()
        directives[name] = [tok.lower() for tok in tokens[1:]]
    return directives


def _check_unhashed_js_cache(client: httpx.Client, base_url: str, path: str) -> CheckResult:
    name = f"cache_control:{path}"
    target = f"GET {path}"
    expected = "HTTP 200; Cache-Control contains no-cache or no-store, and not immutable"
    try:
        response = client.get(f"{base_url}{path}")
    except httpx.HTTPError as exc:
        return CheckResult(
            name=name, target=target, passed=False, expected=expected, actual=_format_error(exc)
        )

    cache_control = response.headers.get("cache-control", "")
    directives = _parse_cache_control(cache_control)
    has_revalidation = ("no-cache" in directives) or ("no-store" in directives)
    is_immutable = "immutable" in directives
    actual_cc = cache_control if cache_control else "(missing)"
    actual = f"HTTP {response.status_code}; Cache-Control: {actual_cc}"

    problems: list[str] = []
    if response.status_code != 200:
        problems.append(f"expected HTTP 200, got {response.status_code}")
    if not has_revalidation:
        problems.append("missing no-cache or no-store directive")
    if is_immutable:
        problems.append("must not contain immutable directive")

    return CheckResult(
        name=name,
        target=target,
        passed=not problems,
        expected=expected,
        actual=actual,
        detail="; ".join(problems),
    )


def _permissions_policy_expected(allow_microphone_self: bool) -> str:
    if allow_microphone_self:
        return "HTTP 200; Permissions-Policy contains microphone=() or microphone=(self)"
    return "HTTP 200; Permissions-Policy contains microphone=()"


def _evaluate_security_headers(
    headers: Mapping[str, str],
    status_code: int,
    *,
    allow_microphone_self: bool = False,
) -> list[CheckResult]:
    target = "GET /"
    results: list[CheckResult] = []
    status_note = "" if status_code == 200 else f"HTTP {status_code}; "

    # Strict-Transport-Security
    hsts = headers.get("strict-transport-security", "").strip()
    results.append(
        CheckResult(
            name="header:strict-transport-security",
            target=target,
            passed=status_code == 200 and bool(hsts),
            expected="HTTP 200; Strict-Transport-Security present",
            actual=f"{status_note}{hsts or '(missing)'}",
            detail=""
            if (status_code == 200 and hsts)
            else "Strict-Transport-Security header missing or non-200 response",
        )
    )

    # X-Content-Type-Options
    xcto = headers.get("x-content-type-options", "").strip()
    xcto_ok = status_code == 200 and xcto.lower() == "nosniff"
    results.append(
        CheckResult(
            name="header:x-content-type-options",
            target=target,
            passed=xcto_ok,
            expected="HTTP 200; X-Content-Type-Options == nosniff",
            actual=f"{status_note}{xcto or '(missing)'}",
            detail="" if xcto_ok else "X-Content-Type-Options must equal nosniff",
        )
    )

    # X-Frame-Options
    xfo = headers.get("x-frame-options", "").strip()
    xfo_ok = status_code == 200 and xfo.upper() == "DENY"
    results.append(
        CheckResult(
            name="header:x-frame-options",
            target=target,
            passed=xfo_ok,
            expected="HTTP 200; X-Frame-Options == DENY",
            actual=f"{status_note}{xfo or '(missing)'}",
            detail="" if xfo_ok else "X-Frame-Options must equal DENY",
        )
    )

    # Permissions-Policy (microphone=(), or microphone=(self) when explicitly allowed)
    allowed_mic_values = ("()", "(self)") if allow_microphone_self else ("()",)
    expected_mic_desc = "microphone=() or microphone=(self)" if allow_microphone_self else "microphone=()"
    pp_expected = _permissions_policy_expected(allow_microphone_self)
    pp_raw = headers.get("permissions-policy", "").strip()
    pp_map, pp_malformed = _parse_permissions_policy(pp_raw) if pp_raw else ({}, [])
    mic_value = pp_map.get("microphone")
    pp_ok = status_code == 200 and bool(pp_raw) and not pp_malformed and mic_value in allowed_mic_values
    if not pp_raw:
        pp_actual = f"{status_note}(missing)"
        pp_detail = "Permissions-Policy header missing"
    elif pp_malformed:
        pp_actual = f"{status_note}{pp_raw}"
        pp_detail = f"malformed Permissions-Policy entries: {', '.join(pp_malformed)}"
    elif mic_value is None:
        pp_actual = f"{status_note}{pp_raw}"
        pp_detail = f"{expected_mic_desc} missing from Permissions-Policy"
    elif mic_value not in allowed_mic_values:
        pp_actual = f"{status_note}microphone={mic_value}"
        pp_detail = f"expected {expected_mic_desc}, got microphone={mic_value}"
    elif status_code != 200:
        pp_actual = f"{status_note}microphone={mic_value}"
        pp_detail = f"expected HTTP 200, got {status_code}"
    else:
        pp_actual = f"microphone={mic_value}"
        pp_detail = ""
    results.append(
        CheckResult(
            name="header:permissions-policy",
            target=target,
            passed=pp_ok,
            expected=pp_expected,
            actual=pp_actual,
            detail=pp_detail,
        )
    )

    # Content-Security-Policy (object-src 'none' and frame-ancestors 'none')
    csp_raw = headers.get("content-security-policy", "").strip()
    csp_map = _parse_csp(csp_raw) if csp_raw else {}
    obj_src = csp_map.get("object-src")
    frame_anc = csp_map.get("frame-ancestors")
    csp_problems: list[str] = []
    if status_code != 200:
        csp_problems.append(f"expected HTTP 200, got {status_code}")
    if not csp_raw:
        csp_problems.append("Content-Security-Policy header missing")
    else:
        if obj_src != ["'none'"]:
            found = " ".join(obj_src) if obj_src is not None else "(missing)"
            csp_problems.append(f"object-src must be 'none' (got {found})")
        if frame_anc != ["'none'"]:
            found = " ".join(frame_anc) if frame_anc is not None else "(missing)"
            csp_problems.append(f"frame-ancestors must be 'none' (got {found})")

    if not csp_raw:
        csp_actual = f"{status_note}(missing)"
    else:
        obj_disp = f"object-src {' '.join(obj_src)}" if obj_src is not None else "object-src (missing)"
        fa_disp = (
            f"frame-ancestors {' '.join(frame_anc)}" if frame_anc is not None else "frame-ancestors (missing)"
        )
        csp_actual = f"{status_note}{obj_disp}; {fa_disp}"

    results.append(
        CheckResult(
            name="header:content-security-policy",
            target=target,
            passed=not csp_problems,
            expected="HTTP 200; Content-Security-Policy with object-src 'none' and frame-ancestors 'none'",
            actual=csp_actual,
            detail="; ".join(csp_problems),
        )
    )
    return results


def _check_root_security_headers(
    client: httpx.Client,
    base_url: str,
    *,
    allow_microphone_self: bool = False,
) -> list[CheckResult]:
    try:
        response = client.get(f"{base_url}/")
    except httpx.HTTPError as exc:
        err = _format_error(exc)
        specs = (
            ("header:strict-transport-security", "HTTP 200; Strict-Transport-Security present"),
            ("header:x-content-type-options", "HTTP 200; X-Content-Type-Options == nosniff"),
            ("header:x-frame-options", "HTTP 200; X-Frame-Options == DENY"),
            ("header:permissions-policy", _permissions_policy_expected(allow_microphone_self)),
            (
                "header:content-security-policy",
                "HTTP 200; Content-Security-Policy with object-src 'none' and frame-ancestors 'none'",
            ),
        )
        return [
            CheckResult(name=name, target="GET /", passed=False, expected=expected, actual=err, detail=err)
            for name, expected in specs
        ]
    return _evaluate_security_headers(
        response.headers,
        response.status_code,
        allow_microphone_self=allow_microphone_self,
    )


def _check_healthz(
    client: httpx.Client,
    base_url: str,
    health_path: str = DEFAULT_HEALTH_PATH,
) -> CheckResult:
    name = f"status:{health_path}"
    target = f"GET {health_path}"
    expected = "HTTP 200"
    try:
        response = client.get(f"{base_url}{health_path}")
    except httpx.HTTPError as exc:
        return CheckResult(
            name=name, target=target, passed=False, expected=expected, actual=_format_error(exc)
        )

    passed = response.status_code == 200
    return CheckResult(
        name=name,
        target=target,
        passed=passed,
        expected=expected,
        actual=f"HTTP {response.status_code}",
        detail="" if passed else f"expected HTTP 200, got {response.status_code}",
    )


def _check_mcp_unauthenticated(client: httpx.Client, base_url: str) -> CheckResult:
    name = "auth:POST /mcp"
    target = "POST /mcp"
    expected = "HTTP 401 (never 200)"
    try:
        response = client.post(
            f"{base_url}/mcp",
            headers=MCP_PROBE_HEADERS,
            json=MCP_PROBE_PAYLOAD,
        )
    except httpx.HTTPError as exc:
        return CheckResult(
            name=name, target=target, passed=False, expected=expected, actual=_format_error(exc)
        )

    passed = response.status_code == 401
    if response.status_code == 200:
        detail = "anonymous POST /mcp returned 200; MCP endpoint is exposed without auth"
    elif not passed:
        detail = f"expected HTTP 401 for anonymous caller, got {response.status_code}"
    else:
        detail = ""
    return CheckResult(
        name=name,
        target=target,
        passed=passed,
        expected=expected,
        actual=f"HTTP {response.status_code}",
        detail=detail,
    )


def _check_share_nonexistent(client: httpx.Client, base_url: str) -> CheckResult:
    name = f"route:{SHARE_PROBE_PATH}"
    target = f"GET {SHARE_PROBE_PATH}"
    expected = "HTTP 404 (never SPA HTML 200)"
    try:
        response = client.get(f"{base_url}{SHARE_PROBE_PATH}")
    except httpx.HTTPError as exc:
        return CheckResult(
            name=name, target=target, passed=False, expected=expected, actual=_format_error(exc)
        )

    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip()
    passed = response.status_code == 404
    actual = (
        f"HTTP {response.status_code} ({content_type})" if content_type else f"HTTP {response.status_code}"
    )
    if response.status_code == 200 and "html" in content_type.lower():
        detail = "returned SPA HTML 200 instead of backend 404; check Hosting /share/** rewrite"
    elif not passed:
        detail = f"expected HTTP 404, got {response.status_code}"
    else:
        detail = ""
    return CheckResult(
        name=name,
        target=target,
        passed=passed,
        expected=expected,
        actual=actual,
        detail=detail,
    )


def audit_live_site(
    base_url: str = DEFAULT_BASE_URL,
    *,
    health_path: str = DEFAULT_HEALTH_PATH,
    allow_microphone_self: bool = False,
    timeout: float = DEFAULT_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
    client: httpx.Client | None = None,
) -> AuditReport:
    """Run all read-only live-site smoke checks against ``base_url``.

    Callers may inject an ``httpx.BaseTransport`` (e.g., ``httpx.MockTransport``)
    or a pre-configured ``httpx.Client`` for offline testing. An injected client
    remains owned by the caller and is not closed by this function.
    """
    if timeout <= 0:
        raise ValueError(f"timeout must be positive, got {timeout!r}")
    normalized_url = _normalize_base_url(base_url)
    normalized_health_path = _normalize_health_path(health_path)

    def _run_with(http_client: httpx.Client) -> list[CheckResult]:
        checks: list[CheckResult] = [
            _check_unhashed_js_cache(http_client, normalized_url, path) for path in UNHASHED_JS_PATHS
        ]
        checks.extend(
            _check_root_security_headers(
                http_client,
                normalized_url,
                allow_microphone_self=allow_microphone_self,
            )
        )
        checks.append(_check_healthz(http_client, normalized_url, normalized_health_path))
        checks.append(_check_mcp_unauthenticated(http_client, normalized_url))
        checks.append(_check_share_nonexistent(http_client, normalized_url))
        return checks

    if client is not None:
        checks = _run_with(client)
    else:
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(timeout),
            "follow_redirects": False,
            "headers": {"User-Agent": "barogroove-live-smoke-audit/1.0"},
        }
        if transport is not None:
            client_kwargs["transport"] = transport
        with httpx.Client(**client_kwargs) as owned_client:
            checks = _run_with(owned_client)

    passed_count = sum(1 for check in checks if check.passed)
    failed_count = len(checks) - passed_count
    return AuditReport(
        base_url=normalized_url,
        passed=failed_count == 0,
        total=len(checks),
        passed_count=passed_count,
        failed_count=failed_count,
        checks=tuple(checks),
    )


def _escape_md(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").replace("|", "\\|")


def format_markdown_report(report: AuditReport) -> str:
    """Render an :class:`AuditReport` as a concise Markdown summary table."""
    lines: list[str] = [
        "### BaroGroove Live-Site Smoke Audit",
        "",
        f"- **Base URL**: `{report.base_url}`",
        f"- **Status**: `{'PASS' if report.passed else 'FAIL'}`",
        f"- **Checks**: `{report.passed_count}/{report.total}` passed (`{report.failed_count}` failed)",
        "",
        "| Check | Target | Status | Expected | Actual |",
        "| :--- | :--- | :---: | :--- | :--- |",
    ]
    for check in report.checks:
        status = "PASS" if check.passed else "FAIL"
        actual_cell = (
            f"{check.actual} ({check.detail})" if (not check.passed and check.detail) else check.actual
        )
        lines.append(
            f"| `{_escape_md(check.name)}` | `{_escape_md(check.target)}` | {status} "
            f"| {_escape_md(check.expected)} | {_escape_md(actual_cell)} |"
        )
    return "\n".join(lines)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Zero-credential, read-only live-site smoke audit for BaroGroove "
            "(Cache-Control, security headers, /api/healthz, anonymous POST /mcp, /share 404)."
        )
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Target origin URL (default: {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--health-path",
        default=DEFAULT_HEALTH_PATH,
        help=f"Health probe path (default: {DEFAULT_HEALTH_PATH}).",
    )
    parser.add_argument(
        "--allow-microphone-self",
        action="store_true",
        default=False,
        help=(
            "Accept Permissions-Policy microphone=(self) in addition to microphone=() "
            "(for documented Advisor voice input)."
        ),
    )
    fmt_group = parser.add_mutually_exclusive_group()
    fmt_group.add_argument(
        "--json",
        dest="output_format",
        action="store_const",
        const="json",
        help="Emit machine-readable JSON output.",
    )
    fmt_group.add_argument(
        "--markdown",
        dest="output_format",
        action="store_const",
        const="markdown",
        help="Emit a Markdown summary table (default).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        help=f"Per-request timeout in seconds (default: {DEFAULT_TIMEOUT_S:g}).",
    )
    parser.set_defaults(output_format="markdown")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning ``0`` when all checks pass and ``1`` otherwise."""
    args = _parse_args(argv)
    try:
        report = audit_live_site(
            args.base_url,
            health_path=args.health_path,
            allow_microphone_self=args.allow_microphone_self,
            timeout=args.timeout,
        )
    except ValueError as exc:
        if args.output_format == "json":
            print(json.dumps({"base_url": args.base_url, "passed": False, "error": str(exc)}, indent=2))
        else:
            print(f"ERROR: {exc}")
        return 1

    if args.output_format == "json":
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_markdown_report(report))

    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
