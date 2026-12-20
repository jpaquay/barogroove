"""Offline structural checks for the Firestore rules unit-test harness."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = REPO_ROOT / "firebase_cfg" / "firestore.rules"
HARNESS_DIR = REPO_ROOT / "firebase_cfg" / "rules-tests"
PACKAGE_JSON_PATH = HARNESS_DIR / "package.json"
TEST_FILE_PATH = HARNESS_DIR / "firestore.rules.test.mjs"
README_PATH = HARNESS_DIR / "README.md"
SECURITY_DOC_PATH = REPO_ROOT / "docs" / "SECURITY_HARDENING.md"


def _strip_rules_comments(text: str) -> str:
    return "\n".join(line.split("//", 1)[0] for line in text.splitlines())


def _extract_rule_collections(rules_text: str) -> list[str]:
    code = _strip_rules_comments(rules_text)
    collections = re.findall(r"\bmatch\s+/([A-Za-z0-9_-]+)/", code)
    # Exclude the top-level /databases/{database}/documents container.
    return sorted({name for name in collections if name != "databases"})


def test_rules_harness_package_json_is_valid_esm() -> None:
    assert PACKAGE_JSON_PATH.is_file(), f"Missing {PACKAGE_JSON_PATH}"
    pkg = json.loads(PACKAGE_JSON_PATH.read_text(encoding="utf-8"))

    assert pkg.get("type") == "module"
    assert pkg.get("private") is True
    dev_deps = pkg.get("devDependencies", {})
    assert "@firebase/rules-unit-testing" in dev_deps
    assert "firebase" in dev_deps

    test_script = pkg.get("scripts", {}).get("test", "")
    assert "node --test" in test_script
    assert "firestore.rules.test.mjs" in test_script


def test_rules_harness_js_syntax() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node binary not installed in environment")

    assert TEST_FILE_PATH.is_file(), f"Missing {TEST_FILE_PATH}"
    proc = subprocess.run(
        [node, "--check", str(TEST_FILE_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check failed:\n{proc.stdout}\n{proc.stderr}"


def test_rules_harness_covers_every_firestore_collection() -> None:
    rules_text = RULES_PATH.read_text(encoding="utf-8")
    test_text = TEST_FILE_PATH.read_text(encoding="utf-8")

    collections = _extract_rule_collections(rules_text)
    assert collections, "Expected at least one match /<collection>/... block in firestore.rules"

    missing = [name for name in collections if name not in test_text]
    assert not missing, f"Collections missing from firestore.rules.test.mjs: {missing}"


def test_rules_harness_covers_core_security_assertions() -> None:
    test_text = TEST_FILE_PATH.read_text(encoding="utf-8")
    lower = test_text.lower()

    assert "assertFails" in test_text
    assert "assertSucceeds" in test_text
    assert "unauthenticated" in lower
    assert "default deny" in lower
    assert "initializeTestEnvironment" in test_text
    assert "firestore.rules" in test_text


def test_rules_harness_docs_reference_real_command() -> None:
    assert README_PATH.is_file(), f"Missing {README_PATH}"
    readme = README_PATH.read_text(encoding="utf-8")
    sec_doc = SECURITY_DOC_PATH.read_text(encoding="utf-8")

    expected_cmd = (
        "firebase emulators:exec --only firestore --config firebase_cfg/firebase.json "
        '"npm --prefix firebase_cfg/rules-tests test"'
    )
    assert expected_cmd in readme
    assert expected_cmd in sec_doc
