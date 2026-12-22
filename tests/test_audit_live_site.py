"""Offline mocked tests for scripts.audit_live_site."""

from __future__ import annotations

import json
import subprocess
import sys

import httpx
import pytest

from scripts import audit_live_site as audit

VALID_CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)


def _baseline_root_headers() -> dict[str, str]:
    return {
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains; preload",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Permissions-Policy": "geolocation=(self), microphone=(), camera=(), payment=(), usb=()",
        "Content-Security-Policy": VALID_CSP,
        "Content-Type": "text/html; charset=utf-8",
    }


def _make_handler(
    *,
    js_cache: dict[str, str] | None = None,
    root_headers: dict[str, str] | None = None,
    health_path: str = audit.DEFAULT_HEALTH_PATH,
    healthz_status: int = 200,
    mcp_status: int = 401,
    share_status: int = 404,
    share_content_type: str = "application/json",
    error_paths: dict[str, Exception] | None = None,
    recorded: list[httpx.Request] | None = None,
):
    js_headers = {path: "no-cache, no-store, must-revalidate" for path in audit.UNHASHED_JS_PATHS}
    if js_cache:
        js_headers.update(js_cache)
    headers_root = _baseline_root_headers() if root_headers is None else root_headers
    errors = error_paths or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if recorded is not None:
            recorded.append(request)
        path = request.url.path
        if path in errors:
            raise errors[path]
        if path in js_headers:
            return httpx.Response(
                200,
                headers={"Cache-Control": js_headers[path], "Content-Type": "application/javascript"},
                text="// stub",
            )
        if path == "/":
            return httpx.Response(200, headers=headers_root, text="<!doctype html>")
        if path == health_path:
            return httpx.Response(healthz_status, json={"status": "ok"})
        if path == "/mcp" and request.method == "POST":
            return httpx.Response(mcp_status, json={"error": "unauthorized"})
        if path == audit.SHARE_PROBE_PATH:
            body = "<!doctype html>" if "html" in share_content_type else '{"detail":"not found"}'
            return httpx.Response(share_status, headers={"Content-Type": share_content_type}, text=body)
        return httpx.Response(404, text="unexpected path")

    return handler


def _patch_client(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def factory(**kwargs):
        kwargs["transport"] = transport
        return real_client(**kwargs)

    monkeypatch.setattr(audit.httpx, "Client", factory)


def test_all_green_json_mode(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    recorded: list[httpx.Request] = []
    _patch_client(monkeypatch, _make_handler(recorded=recorded))

    rc = audit.main(["--base-url", "https://bg.netdev.be/", "--json", "--timeout", "5"])
    out = capsys.readouterr().out
    payload = json.loads(out)

    assert rc == 0
    assert payload["base_url"] == "https://bg.netdev.be"
    assert payload["passed"] is True
    assert payload["summary"]["failed"] == 0
    assert payload["summary"]["total"] == payload["summary"]["passed"] == 12
    assert all(check["passed"] for check in payload["checks"])

    health_reqs = [req for req in recorded if req.url.path == "/api/healthz"]
    assert len(health_reqs) == 1
    assert health_reqs[0].method == "GET"

    mcp_reqs = [req for req in recorded if req.url.path == "/mcp"]
    assert len(mcp_reqs) == 1
    assert mcp_reqs[0].method == "POST"
    assert "authorization" not in {k.lower() for k in mcp_reqs[0].headers}
    assert mcp_reqs[0].headers["accept"] == "application/json, text/event-stream"
    assert json.loads(mcp_reqs[0].content.decode("utf-8"))["jsonrpc"] == "2.0"


def test_all_green_markdown_mode(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _patch_client(monkeypatch, _make_handler())

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--markdown"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "### BaroGroove Live-Site Smoke Audit" in out
    assert "`PASS`" in out
    assert "| Check | Target | Status | Expected | Actual |" in out
    assert "`cache_control:/nd-analytics.js`" in out
    assert "`status:/api/healthz`" in out
    assert "`auth:POST /mcp`" in out
    assert "`route:/share/nonexistent-audit-probe`" in out


@pytest.mark.parametrize(
    ("path", "cache_control"),
    [
        ("/nd-analytics.js", "public, max-age=31536000, immutable"),
        ("/sw.js", "public, max-age=3600"),
        ("/boot.js", "no-cache, immutable"),
        ("/main.dart.js", ""),
    ],
)
def test_stale_js_cache_control_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: str,
    cache_control: str,
) -> None:
    _patch_client(monkeypatch, _make_handler(js_cache={path: cache_control}))

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["passed"] is False
    failed = [check for check in payload["checks"] if not check["passed"]]
    assert len(failed) == 1
    assert failed[0]["name"] == f"cache_control:{path}"
    assert "no-cache or no-store" in failed[0]["expected"]
    expected_marker = cache_control if cache_control else "(missing)"
    assert expected_marker in failed[0]["actual"]


def test_permissions_policy_microphone_self_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    headers = _baseline_root_headers()
    headers["Permissions-Policy"] = "geolocation=(self), microphone=(self), camera=()"
    _patch_client(monkeypatch, _make_handler(root_headers=headers))

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    failed = [check for check in payload["checks"] if not check["passed"]]
    assert len(failed) == 1
    assert failed[0]["name"] == "header:permissions-policy"
    assert "microphone=()" in failed[0]["expected"]
    assert "microphone=(self)" in failed[0]["actual"]


def test_permissions_policy_allow_microphone_self_passes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    headers = _baseline_root_headers()
    headers["Permissions-Policy"] = "geolocation=(self), microphone=(self), camera=()"
    _patch_client(monkeypatch, _make_handler(root_headers=headers))

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--allow-microphone-self", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["passed"] is True
    by_name = {check["name"]: check for check in payload["checks"]}
    pp_check = by_name["header:permissions-policy"]
    assert pp_check["passed"] is True
    assert "microphone=(self)" in pp_check["expected"]
    assert pp_check["actual"] == "microphone=(self)"


def test_permissions_policy_allow_microphone_self_still_accepts_empty_allowlist() -> None:
    report = audit.audit_live_site(
        allow_microphone_self=True,
        transport=httpx.MockTransport(_make_handler()),
    )

    assert report.passed is True
    pp_check = next(check for check in report.checks if check.name == "header:permissions-policy")
    assert pp_check.passed is True
    assert pp_check.actual == "microphone=()"


@pytest.mark.parametrize(
    "bad_policy",
    [
        "geolocation=(self), microphone=*, camera=()",
        'geolocation=(self), microphone=(self "https://evil.example"), camera=()',
        "geolocation=(self), camera=()",
    ],
)
def test_permissions_policy_allow_microphone_self_rejects_overly_broad_or_missing(
    bad_policy: str,
) -> None:
    headers = _baseline_root_headers()
    headers["Permissions-Policy"] = bad_policy
    report = audit.audit_live_site(
        allow_microphone_self=True,
        transport=httpx.MockTransport(_make_handler(root_headers=headers)),
    )

    assert report.passed is False
    failed = [check for check in report.checks if not check.passed]
    assert [c.name for c in failed] == ["header:permissions-policy"]
    assert "microphone=() or microphone=(self)" in failed[0].expected


def test_permissions_policy_missing_microphone_fails() -> None:
    headers = _baseline_root_headers()
    headers["Permissions-Policy"] = "geolocation=(self), camera=()"
    report = audit.audit_live_site(transport=httpx.MockTransport(_make_handler(root_headers=headers)))

    assert report.passed is False
    failed = [check for check in report.checks if not check.passed]
    assert [c.name for c in failed] == ["header:permissions-policy"]
    assert "microphone=()" in failed[0].detail


@pytest.mark.parametrize(
    ("missing_or_bad", "value", "expected_name"),
    [
        ("Strict-Transport-Security", None, "header:strict-transport-security"),
        ("X-Content-Type-Options", "sniff", "header:x-content-type-options"),
        ("X-Frame-Options", "SAMEORIGIN", "header:x-frame-options"),
        ("Content-Security-Policy", None, "header:content-security-policy"),
        (
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'",
            "header:content-security-policy",
        ),
        (
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'",
            "header:content-security-policy",
        ),
        (
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none' https://evil.example; frame-ancestors 'none'",
            "header:content-security-policy",
        ),
    ],
)
def test_security_header_failures(
    missing_or_bad: str,
    value: str | None,
    expected_name: str,
) -> None:
    headers = _baseline_root_headers()
    if value is None:
        headers.pop(missing_or_bad)
    else:
        headers[missing_or_bad] = value

    report = audit.audit_live_site(transport=httpx.MockTransport(_make_handler(root_headers=headers)))
    assert report.passed is False
    failed = [check for check in report.checks if not check.passed]
    assert len(failed) == 1
    assert failed[0].name == expected_name
    assert failed[0].expected
    assert failed[0].actual


def test_healthz_404_fails(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _patch_client(monkeypatch, _make_handler(healthz_status=404))

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    failed = [check for check in payload["checks"] if not check["passed"]]
    assert [c["name"] for c in failed] == ["status:/api/healthz"]
    assert failed[0]["target"] == "GET /api/healthz"
    assert failed[0]["expected"] == "HTTP 200"
    assert failed[0]["actual"] == "HTTP 404"


def test_custom_health_path_passes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded: list[httpx.Request] = []
    _patch_client(monkeypatch, _make_handler(health_path="/healthz", recorded=recorded))

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--health-path", "/healthz", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["passed"] is True
    by_name = {check["name"]: check for check in payload["checks"]}
    assert by_name["status:/healthz"]["target"] == "GET /healthz"
    assert by_name["status:/healthz"]["passed"] is True
    assert any(req.url.path == "/healthz" for req in recorded)
    assert all(req.url.path != "/api/healthz" for req in recorded)


def test_custom_health_path_404_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_client(monkeypatch, _make_handler(health_path="/healthz", healthz_status=404))

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--health-path", "/healthz", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    failed = [check for check in payload["checks"] if not check["passed"]]
    assert [c["name"] for c in failed] == ["status:/healthz"]
    assert failed[0]["actual"] == "HTTP 404"


@pytest.mark.parametrize(
    "bad_path", ["healthz", "", "//evil.example/healthz", "/api/healthz?foo=1", "/api/healthz#x"]
)
def test_invalid_health_path_returns_exit_1(bad_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    rc = audit.main(["--base-url", "https://bg.netdev.be", "--health-path", bad_path, "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["passed"] is False
    assert "error" in payload


def test_anonymous_mcp_200_fails(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _patch_client(monkeypatch, _make_handler(mcp_status=200))

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    failed = [check for check in payload["checks"] if not check["passed"]]
    assert [c["name"] for c in failed] == ["auth:POST /mcp"]
    assert "401" in failed[0]["expected"]
    assert failed[0]["actual"] == "HTTP 200"
    assert "exposed" in failed[0]["detail"]


def test_share_probe_200_html_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_client(
        monkeypatch,
        _make_handler(share_status=200, share_content_type="text/html; charset=utf-8"),
    )

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    failed = [check for check in payload["checks"] if not check["passed"]]
    assert [c["name"] for c in failed] == [f"route:{audit.SHARE_PROBE_PATH}"]
    assert "404" in failed[0]["expected"]
    assert "HTTP 200" in failed[0]["actual"]
    assert "text/html" in failed[0]["actual"]
    assert "SPA HTML 200" in failed[0]["detail"]


def test_network_error_and_timeout_degrade_gracefully(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_client(
        monkeypatch,
        _make_handler(
            error_paths={
                "/api/healthz": httpx.ConnectError("connection refused"),
                "/mcp": httpx.ReadTimeout("timed out after 10s"),
                "/": httpx.ConnectTimeout("root connect timed out"),
            }
        ),
    )

    rc = audit.main(["--base-url", "https://bg.netdev.be", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["passed"] is False
    by_name = {check["name"]: check for check in payload["checks"]}
    assert "ConnectError" in by_name["status:/api/healthz"]["actual"]
    assert "ReadTimeout" in by_name["auth:POST /mcp"]["actual"]
    assert "ConnectTimeout" in by_name["header:strict-transport-security"]["actual"]
    assert by_name["cache_control:/nd-analytics.js"]["passed"] is True
    assert by_name[f"route:{audit.SHARE_PROBE_PATH}"]["passed"] is True


def test_injected_client_is_not_closed() -> None:
    transport = httpx.MockTransport(_make_handler())
    with httpx.Client(transport=transport) as client:
        report = audit.audit_live_site("https://bg.netdev.be", client=client)
        assert report.passed is True
        assert client.is_closed is False


@pytest.mark.parametrize("bad_url", ["ftp://bg.netdev.be", "bg.netdev.be", "https://bg.netdev.be?x=1"])
def test_invalid_base_url_returns_exit_1(bad_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    rc = audit.main(["--base-url", bad_url, "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["passed"] is False
    assert "error" in payload


def test_cli_help_exits_zero() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.audit_live_site", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--base-url" in proc.stdout
    assert "--health-path" in proc.stdout
    assert "--allow-microphone-self" in proc.stdout
    assert "--json" in proc.stdout
    assert "--markdown" in proc.stdout
