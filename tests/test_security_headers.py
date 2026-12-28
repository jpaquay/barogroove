"""Offline security audit tests for Firebase Hosting headers, CSP, and Firestore rules."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FIREBASE_JSON_PATH = REPO_ROOT / "firebase_cfg" / "firebase.json"
FIRESTORE_RULES_PATH = REPO_ROOT / "firebase_cfg" / "firestore.rules"
VOICE_IO_WEB_PATH = REPO_ROOT / "web" / "src" / "lib" / "voice.ts"


def _load_firebase_json() -> dict[str, Any]:
    assert FIREBASE_JSON_PATH.is_file(), f"Missing {FIREBASE_JSON_PATH}"
    return json.loads(FIREBASE_JSON_PATH.read_text(encoding="utf-8"))


def _catch_all_headers(cfg: dict[str, Any]) -> dict[str, str]:
    blocks = [b for b in cfg["hosting"]["headers"] if b["source"] == "**"]
    assert len(blocks) == 1, "Expected exactly one catch-all '**' header block"
    return {h["key"]: h["value"] for h in blocks[0]["headers"]}


def _parse_csp(csp_value: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for raw_part in csp_value.split(";"):
        part = raw_part.strip()
        if not part:
            continue
        tokens = part.split()
        name = tokens[0].lower()
        assert name not in directives, f"Duplicate CSP directive: {name}"
        directives[name] = tokens[1:]
    return directives


def _parse_permissions_policy(value: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in value.split(","):
        entry = item.strip()
        if not entry:
            continue
        key, sep, allowlist = entry.partition("=")
        assert sep == "=", f"Malformed Permissions-Policy entry: {entry!r}"
        parsed[key.strip()] = allowlist.strip()
    return parsed


def _strip_rules_comments(text: str) -> str:
    return "\n".join(line.split("//", 1)[0] for line in text.splitlines())


def _extract_match_block(code: str, pattern: str) -> str:
    match = re.search(pattern, code)
    assert match is not None, f"Could not find match block for pattern: {pattern}"
    start = match.end() - 1
    assert code[start] == "{"
    depth = 0
    for idx in range(start, len(code)):
        ch = code[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return code[start + 1 : idx]
    raise AssertionError(f"Unclosed match block for pattern: {pattern}")


class TestSecurityHeaders:
    """Verify baseline HTTP security headers and Cache-Control overrides in firebase.json."""

    @pytest.fixture(scope="class")
    @staticmethod
    def cfg() -> dict[str, Any]:
        return _load_firebase_json()

    @pytest.fixture(scope="class")
    @staticmethod
    def headers(cfg: dict[str, Any]) -> dict[str, str]:
        return _catch_all_headers(cfg)

    def test_hsts_header_is_strict_and_preload_ready(self, headers: dict[str, str]) -> None:
        hsts = headers.get("Strict-Transport-Security", "")
        max_age_match = re.search(r"max-age=(\d+)", hsts)
        assert max_age_match is not None, f"Missing max-age in HSTS: {hsts!r}"
        assert int(max_age_match.group(1)) >= 31536000
        assert "includeSubDomains" in hsts
        assert "preload" in hsts

    def test_clickjacking_and_sniffing_headers(self, headers: dict[str, str]) -> None:
        assert headers.get("X-Frame-Options") == "DENY"
        assert headers.get("X-Content-Type-Options") == "nosniff"
        assert headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
        assert headers.get("Cross-Origin-Opener-Policy") == "unsafe-none"

    def test_permissions_policy_matches_frontend_capabilities(self, headers: dict[str, str]) -> None:
        policy = _parse_permissions_policy(headers.get("Permissions-Policy", ""))
        for disabled in ("camera", "payment", "usb"):
            assert policy.get(disabled) == "()", f"{disabled} must be disabled in Permissions-Policy"
        assert "interest-cohort" not in policy
        assert policy.get("geolocation") == "(self)"
        # Advisor voice input in frontend/lib/advisor/voice_io_web.dart actively uses
        # SpeechRecognition / webkitSpeechRecognition; retain microphone=(self) while used.
        assert VOICE_IO_WEB_PATH.is_file()
        voice_src = VOICE_IO_WEB_PATH.read_text(encoding="utf-8")
        if "SpeechRecognition" in voice_src:
            assert policy.get("microphone") == "(self)"
        else:
            assert policy.get("microphone") == "()"

    @pytest.mark.parametrize(
        "source",
        [
            "/",
            "/index.html",
            "/sw.js",
            "/nd-analytics.js",
            "/version.json",
            "/manifest.json",
        ],
    )
    def test_unhashed_shell_and_js_have_no_cache_overrides(self, cfg: dict[str, Any], source: str) -> None:
        header_blocks = cfg["hosting"]["headers"]
        matched = [
            h["value"]
            for block in header_blocks
            if block["source"] == source
            for h in block["headers"]
            if h["key"] == "Cache-Control"
        ]
        assert matched, f"Missing Cache-Control override for {source}"
        val = matched[-1]
        for token in ("no-cache", "no-store", "must-revalidate"):
            assert token in val, f"Expected {token!r} in Cache-Control for {source}, got {val!r}"

    def test_api_responses_are_no_store(self, cfg: dict[str, Any]) -> None:
        matched = [
            h["value"]
            for block in cfg["hosting"]["headers"]
            if block["source"] == "/api/**"
            for h in block["headers"]
            if h["key"] == "Cache-Control"
        ]
        assert matched and "no-store" in matched[-1]


class TestContentSecurityPolicy:
    """Verify tightened CSP directives in firebase_cfg/firebase.json."""

    @pytest.fixture(scope="class")
    @staticmethod
    def csp() -> dict[str, list[str]]:
        headers = _catch_all_headers(_load_firebase_json())
        raw = headers.get("Content-Security-Policy", "")
        assert raw, "Content-Security-Policy header is missing"
        return _parse_csp(raw)

    def test_required_lockdown_directives(self, csp: dict[str, list[str]]) -> None:
        assert csp.get("default-src") == ["'self'"]
        assert csp.get("object-src") == ["'none'"]
        assert csp.get("frame-ancestors") == ["'none'"]
        assert csp.get("base-uri") == ["'self'"]
        assert csp.get("form-action") == ["'self'"]
        assert "'self'" in csp.get("worker-src", [])
        assert "blob:" in csp.get("worker-src", [])

    def test_script_src_disallows_unsafe_eval_and_wildcards(self, csp: dict[str, list[str]]) -> None:
        script_src = csp.get("script-src", [])
        assert "'self'" in script_src
        assert "'wasm-unsafe-eval'" not in script_src
        assert "'unsafe-eval'" not in script_src
        assert "*" not in script_src
        assert "https:" not in script_src
        assert "https://netdev.be" not in script_src
        for required in (
            "https://www.googletagmanager.com",
            "https://www.gstatic.com",
            "https://apis.google.com",
            "https://accounts.google.com",
        ):
            assert required in script_src, f"Missing {required} in script-src"

    def test_img_src_and_media_src_have_no_bare_https_wildcard(self, csp: dict[str, list[str]]) -> None:
        img_src = csp.get("img-src", [])
        assert "https:" not in img_src, "img-src must not allow bare https: wildcard"
        assert "*" not in img_src
        for required in (
            "'self'",
            "data:",
            "blob:",
            "https://bg.netdev.be",
            "https://*.googleusercontent.com",
            "https://i.scdn.co",
            "https://lastfm.freetls.fastly.net",
            "https://*.mzstatic.com",
        ):
            assert required in img_src, f"Missing {required} in img-src"

        media_src = csp.get("media-src", [])
        assert "https:" not in media_src, "media-src must not allow bare https: wildcard"
        assert "*" not in media_src
        assert "'self'" in media_src
        assert "https://*.dzcdn.net" in media_src

    def test_connect_src_is_scoped_without_broad_googleapis_or_rtdb_wildcards(
        self, csp: dict[str, list[str]]
    ) -> None:
        connect_src = csp.get("connect-src", [])
        for forbidden in (
            "*",
            "https:",
            "https://*.googleapis.com",
            "https://*.firebaseio.com",
            "wss://*.firebaseio.com",
        ):
            assert forbidden not in connect_src, f"Overly broad origin {forbidden!r} in connect-src"

        for required in (
            "'self'",
            "https://bg.netdev.be",
            "https://firestore.googleapis.com",
            "https://identitytoolkit.googleapis.com",
            "https://securetoken.googleapis.com",
            "https://firebaseinstallations.googleapis.com",
            "https://accounts.google.com",
            "https://*.firebaseapp.com",
            "https://fonts.gstatic.com",
        ):
            assert required in connect_src, f"Missing required origin {required!r} in connect_src"
        for unused in (
            "https://api.spotify.com",
            "https://ws.audioscrobbler.com",
            "https://itunes.apple.com",
        ):
            assert unused not in connect_src, f"Unused origin {unused!r} still in connect-src"

    def test_frame_style_and_font_src_preserve_integrations(self, csp: dict[str, list[str]]) -> None:
        frame_src = csp.get("frame-src", [])
        for required in (
            "'self'",
            "https://accounts.google.com",
            "https://*.firebaseapp.com",
            "https://open.spotify.com",
        ):
            assert required in frame_src, f"Missing {required!r} in frame-src"

        assert "style-src" not in csp
        style_src_elem = csp.get("style-src-elem", [])
        assert "'self'" in style_src_elem
        assert "https://fonts.googleapis.com" in style_src_elem
        assert "'unsafe-inline'" not in style_src_elem
        assert csp.get("style-src-attr") == ["'unsafe-inline'"]
        assert "https://fonts.gstatic.com" in csp.get("font-src", [])


class TestFirestoreRulesStaticSecurityAudit:
    """Static fail-closed security audit of firebase_cfg/firestore.rules."""

    @pytest.fixture(scope="class")
    @staticmethod
    def rules_code() -> str:
        assert FIRESTORE_RULES_PATH.is_file(), f"Missing {FIRESTORE_RULES_PATH}"
        return _strip_rules_comments(FIRESTORE_RULES_PATH.read_text(encoding="utf-8"))

    def test_rules_version_and_no_wildcard_allow_true(self, rules_code: str) -> None:
        assert re.search(r"^\s*rules_version\s*=\s*'2'\s*;", rules_code, re.MULTILINE)
        assert not re.search(r"\ballow\b[^;]*:\s*if\s+true\b", rules_code)
        assert not re.search(
            r"\ballow\s+(?:read|write|get|list|create|update|delete)(?:\s*,\s*\w+)*\s*;", rules_code
        )

    def test_default_deny_catch_all_is_final_match_block(self, rules_code: str) -> None:
        matches = list(re.finditer(r"match\s+(\S+)\s*\{", rules_code))
        assert matches, "No match blocks found in firestore.rules"
        last_match_path = matches[-1].group(1).strip()
        assert last_match_path == "/{document=**}", (
            f"Last match block must be default deny, got {last_match_path!r}"
        )
        body = _extract_match_block(rules_code, r"match\s+/\{document=\*\*\}\s*\{")
        assert re.search(r"allow\s+read\s*,\s*write\s*:\s*if\s+false\s*;", body)

    def test_signed_in_helper_checks_auth_and_uid(self, rules_code: str) -> None:
        fn_match = re.search(r"function\s+signedIn\(\)\s*\{([^}]+)\}", rules_code, re.DOTALL)
        assert fn_match is not None, "Missing signedIn() helper"
        fn_body = fn_match.group(1)
        assert "request.auth != null" in fn_body
        assert "request.auth.uid != null" in fn_body

    def test_user_paths_are_auth_gated_and_vault_is_locked(self, rules_code: str) -> None:
        users_body = _extract_match_block(rules_code, r"match\s+/users/\{userId\}\s*\{")
        assert "allow read: if isUser(userId);" in users_body
        assert "allow create: if isUser(userId)" in users_body
        assert "allow update: if isUser(userId)" in users_body
        assert "allow delete: if false;" in users_body

        # No recursive wildcard under /users/{userId}
        assert not re.search(r"match\s+/users/\{[^}]+\}/\{[^}]*=\*\*\}", rules_code)
        assert not re.search(r"match\s+/\{[^}]*=\*\*\}", users_body)

        tokens_body = _extract_match_block(users_body, r"match\s+/tokens/\{provider\}\s*\{")
        assert re.search(r"allow\s+read\s*,\s*write\s*:\s*if\s+false\s*;", tokens_body)
        assert "request.auth" not in tokens_body

    @pytest.mark.parametrize(
        ("pattern", "expected_read_gate"),
        [
            (r"match\s+/almanac/\{userId\}\s*\{", "isUser(userId)"),
            (r"match\s+/scrobbles/\{scrobbleId\}\s*\{", "ownsMultiUser()"),
            (r"match\s+/track_catalog/\{catalogId\}\s*\{", "ownsMultiUser()"),
            (r"match\s+/scrobble_summaries/\{summaryId\}\s*\{", "ownsMultiUser()"),
        ],
    )
    def test_backend_owned_collections_block_client_writes(
        self, rules_code: str, pattern: str, expected_read_gate: str
    ) -> None:
        body = _extract_match_block(rules_code, pattern)
        assert expected_read_gate in body
        assert re.search(r"allow\s+write\s*:\s*if\s+false\s*;", body)

    def test_healthcheck_blocks_all_client_access(self, rules_code: str) -> None:
        body = _extract_match_block(rules_code, r"match\s+/_healthcheck/\{docId\}\s*\{")
        assert re.search(r"allow\s+read\s*,\s*write\s*:\s*if\s+false\s*;", body)
