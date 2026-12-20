# Firestore Security Rules Unit Tests

Executable `@firebase/rules-unit-testing` suite (using Node's built-in `node:test` runner) for [`../firestore.rules`](../firestore.rules).

## Prerequisites

- Node.js 20+
- Java 21+ (for `firebase-tools@14`) or Java 25+ (for latest `firebase-tools`, required by the Firestore Emulator)
- Firebase CLI (`firebase-tools`, installed globally or invoked via `npx firebase-tools@14` on Java 21)

## Install

From the repository root:

```bash
npm --prefix firebase_cfg/rules-tests install
```

## Run Against the Firestore Emulator

From the repository root:

```bash
firebase emulators:exec --only firestore --config firebase_cfg/firebase.json "npm --prefix firebase_cfg/rules-tests test"
```

The suite loads `firebase_cfg/firestore.rules` directly relative to `firestore.rules.test.mjs` and respects `FIRESTORE_EMULATOR_HOST` (defaulting to `127.0.0.1:8080`).

## Offline Structure Check

In Python CI (no JVM or emulator required), `tests/test_rules_harness_structure.py` validates `package.json`, checks JavaScript syntax via `node --check`, and verifies every `match /<collection>/...` block in `firebase_cfg/firestore.rules` is covered by `firestore.rules.test.mjs`:

```bash
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run --extra dev pytest tests/test_rules_harness_structure.py -q
```
