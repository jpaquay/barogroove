# Barogroove Security Hardening

This document records the HTTP security-header posture, Content-Security-Policy (CSP) and `Permissions-Policy` audit, Firestore security-rules invariants, the phased migration plan to drop `'unsafe-inline'` for Flutter Web, and the `@firebase/rules-unit-testing` emulator setup for `https://bg.netdev.be` (`barogroove-project`, `europe-west1`).

---

## 1. Current HTTP Security Header Posture (`firebase_cfg/firebase.json`)

Firebase Hosting serves the Flutter Web SPA and proxies `/api/**`, `/auth/**`, `/callback`, `/mcp/**`, `/legacy`, `/healthz`, and `/share/**` to Cloud Run (`barogroove-api`, `europe-west1`). The catch-all `**` header block enforces the following baseline on every response:

| Header | Value | Purpose |
| :--- | :--- | :--- |
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains; preload` | Enforces HTTPS for 1 year across subdomains and qualifies for HSTS preloading. |
| `X-Content-Type-Options` | `nosniff` | Prevents MIME-type sniffing on scripts, stylesheets, and static assets. |
| `X-Frame-Options` | `DENY` | Legacy clickjacking defense complementing `frame-ancestors 'none'`. |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Prevents leaking full URLs / query parameters to third-party origins. |
| `Cross-Origin-Opener-Policy` | `same-origin-allow-popups` | Isolates browsing context while allowing Firebase Auth Google Sign-In popups. |
| `Permissions-Policy` | `geolocation=(self), microphone=(self), camera=(), payment=(), usb=(), interest-cohort=()` | Restricts sensitive browser APIs to explicit first-party needs only. |
| `Content-Security-Policy` | Explicit allow-list (see Section 1.2) | Defense-in-depth against XSS, data exfiltration, and unauthorized framing. |

### 1.1 `Permissions-Policy` & Microphone Audit

A full audit of `frontend/` confirmed that **microphone access is actively used**:

- `frontend/lib/advisor/voice_io_web.dart` instantiates `window.SpeechRecognition` / `window.webkitSpeechRecognition` to capture voice queries for the Barogroove Advisor.
- `frontend/lib/advisor/assistant_controller.dart` and `frontend/lib/advisor/assistant_providers.dart` wire `VoiceIo` into the Advisor UI.
- `backend/app/main.py` mirrors `Permissions-Policy: microphone=(self), geolocation=(self)` (verified by `tests/test_gemini4_upgrade.py`).

Because the Advisor voice feature depends on browser speech recognition, `microphone=(self)` is **intentionally retained** alongside `geolocation=(self)` (used for browser weather lookup). All unused capabilities (`camera`, `payment`, `usb`, `interest-cohort`) remain hard-disabled (`()`).

### 1.2 Content-Security-Policy (CSP) Directives & Tightening

The CSP was audited and tightened to eliminate scheme-wide wildcards and unused third-party origins without breaking Firebase Auth, Firestore Web SDK, Google Fonts, Spotify embeds/API, Last.fm API, iTunes 30-second audio previews, or `bg.netdev.be`:

| Directive | Allowed Sources | Rationale & Tightening Notes |
| :--- | :--- | :--- |
| `default-src` | `'self'` | Strict default fallback. |
| `script-src` | `'self' 'unsafe-inline' 'wasm-unsafe-eval' https://netdev.be https://www.googletagmanager.com https://*.googletagmanager.com https://www.gstatic.com https://apis.google.com https://accounts.google.com` | Flutter Web CanvasKit WASM (`'wasm-unsafe-eval'`, `gstatic.com`), Firebase Auth / Google Sign-In (`apis.google.com`, `accounts.google.com`), and analytics (`netdev.be/nd-analytics.js`, GTM). See Section 2 for dropping `'unsafe-inline'`. |
| `style-src` | `'self' 'unsafe-inline' https://fonts.googleapis.com` | Pre-Flutter boot splash `<style>` and Google Fonts stylesheets. See Section 2 for narrowing `'unsafe-inline'`. |
| `font-src` | `'self' https://fonts.gstatic.com data:` | Bundled fonts, Google Fonts, and CanvasKit data-URI fonts. |
| `img-src` | `'self' data: blob: https://bg.netdev.be https://*.googleusercontent.com https://i.scdn.co https://*.scdn.co https://lastfm.freetls.fastly.net https://*.mzstatic.com https://www.gstatic.com https://www.google-analytics.com https://*.google-analytics.com https://www.googletagmanager.com` | **Tightened**: removed bare `https:` wildcard. Explicitly allows first-party assets, SVG postcard `data:` URIs, CanvasKit `blob:` images, Google profile avatars, Spotify/Last.fm/iTunes album art, and GA/GTM beacons. |
| `media-src` | `'self' blob: https://*.apple.com https://*.mzstatic.com https://p.scdn.co` | **Tightened**: removed bare `https:` wildcard. Scoped to first-party media, local blobs, iTunes 30-second preview streams (`embedded_player.dart`), and Spotify preview streams. |
| `connect-src` | `'self' https://bg.netdev.be https://netdev.be https://www.google-analytics.com https://*.google-analytics.com https://*.analytics.google.com https://*.googletagmanager.com https://apis.google.com https://accounts.google.com https://*.firebaseapp.com https://firestore.googleapis.com https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://firebaseinstallations.googleapis.com https://firebase.googleapis.com https://fonts.googleapis.com https://fonts.gstatic.com https://www.gstatic.com https://*.googleusercontent.com https://api.spotify.com https://ws.audioscrobbler.com https://itunes.apple.com https://*.mzstatic.com https://i.scdn.co https://lastfm.freetls.fastly.net` | **Tightened**: replaced overly broad `https://*.googleapis.com` and unused Realtime Database wildcards (`https://*.firebaseio.com`, `wss://*.firebaseio.com`) with explicit Firebase/Google API origins (`firestore`, `identitytoolkit`, `securetoken`, `firebaseinstallations`, `firebase`, `fonts`). Added `https://itunes.apple.com` and CanvasKit image-fetch origins used by `embedded_player.dart`. |
| `frame-src` | `'self' https://accounts.google.com https://*.firebaseapp.com https://open.spotify.com` | Google Sign-In / Firebase Auth handler frames and Spotify track/playlist embeds. |
| `worker-src` | `'self' blob:` | PWA service worker (`/sw.js`) and CanvasKit web workers. |
| `object-src` | `'none'` | Blocks Flash/Java/plugin object embeds. |
| `base-uri` | `'self'` | Prevents `<base>` tag injection hijacking relative URLs. |
| `form-action` | `'self'` | Restricts HTML form submissions to same-origin endpoints. |
| `frame-ancestors` | `'none'` | Blocks framing of Barogroove by any external origin. |

> **Note on `upgrade-insecure-requests`**: Intentionally omitted from `firebase_cfg/firebase.json` so local `firebase emulators:start` (`http://127.0.0.1:5000`) continues to function without browsers upgrading local HTTP requests to broken HTTPS URLs. In production, HTTPS is enforced by `Strict-Transport-Security: max-age=31536000; includeSubDomains; preload`.

### 1.3 Cache-Control Overrides for Un-Hashed Bootstrappers

Hashed build assets (`/assets/**`, `/canvaskit/**`, `**/*.@(js|css|...)`) are served with `public, max-age=31536000, immutable`. Every un-hashed entrypoint and bootstrap script explicitly overrides caching with `no-cache, no-store, must-revalidate` so clients never pin to stale code:

- `/`, `/index.html`
- `/boot.js`, `/sw.js`, `/nd-analytics.js`
- `/main.dart.js`, `/flutter_bootstrap.js`, `/flutter_service_worker.js`
- `/version.json`, `/manifest.json`
- `/api/**` (`Cache-Control: no-store`)

---

## 2. Nonce / Hash Migration Plan: Dropping `'unsafe-inline'` for Flutter Web

Currently, `'unsafe-inline'` remains in `script-src` and `style-src` because:
1. `frontend/web/index.html` contains an inline `<style>` block for the pre-Flutter dark slate boot splash (`#bg-boot`), and Flutter Web's runtime dynamically sets inline `style` attributes on its canvas/semantics overlay elements.
2. `flutter build web` emits `flutter_bootstrap.js`, which may inline small loader snippets depending on Flutter SDK version and renderer flags. Note that `frontend/web/boot.js` is already externalized.

### Phased Migration Plan

1. **Phase 1 — Externalize Static Boot CSS & Audit Build Output**
   - Extract the `<style>` block in `frontend/web/index.html` into an external `frontend/web/boot.css` (and add a `no-cache, no-store, must-revalidate` override for `/boot.css` in `firebase_cfg/firebase.json`).
   - Run `flutter build web --release` and inspect `frontend/build/web/index.html` and `flutter_bootstrap.js` for any remaining inline `<script>` or `<style>` tags.

2. **Phase 2 — Deploy `Content-Security-Policy-Report-Only` on a Preview Channel**
   - Deploy a Firebase Hosting preview channel with a `Content-Security-Policy-Report-Only` header that removes `'unsafe-inline'` from `script-src` and splits `style-src` into:
     - `style-src-elem 'self' https://fonts.googleapis.com` (no `'unsafe-inline'`)
     - `style-src-attr 'unsafe-inline'` (allows Flutter Web's runtime `element.style.*` mutations without allowing arbitrary `<style>` tag injection)
   - Verify full user journeys (Google Sign-In popup, CanvasKit rendering, Spotify embed, Advisor voice input, DataViz charts, Share postcard) and confirm zero CSP violation reports in DevTools and the reporting endpoint.

3. **Phase 3 — Hash-Pinning (Static Hosting) or Per-Request Nonces (Dynamic Edge)**
   - **Option A — Build-Time SHA-256 Hashes (fits static Firebase Hosting)**:
     - If `flutter build web` injects any deterministic inline `<script>` into `index.html`, compute its SHA-256 digest during CI (`openssl dgst -sha256 -binary | openssl base64`) and stamp `'sha256-<digest>'` into `script-src` in the deployed `firebase.json`.
     - If zero inline `<script>` blocks exist in `frontend/build/web/index.html` (which is true when using external `boot.js` + `flutter_bootstrap.js`), `'unsafe-inline'` can be removed from `script-src` directly without hashes.
   - **Option B — Per-Request Cryptographic Nonces (requires dynamic HTML response)**:
     - Route `/index.html` through Cloud Run or a Cloud Functions / Cloud Load Balancer edge handler that generates a 128-bit CSPRNG nonce per response, injects `nonce="<value>"` into `<script>` tags in `index.html`, and emits `script-src 'nonce-<value>' 'strict-dynamic' 'wasm-unsafe-eval'`.
     - Note: `'strict-dynamic'` propagates trust from nonced bootstrap scripts (`flutter_bootstrap.js`) to dynamically loaded chunks (`main.dart.js`, CanvasKit loader) without widening host allow-lists.

4. **Phase 4 — Enforce & Lock Down Regression Tests**
   - Promote the tested policy to `Content-Security-Policy` (dropping `'unsafe-inline'` from `script-src` and `style-src-elem`).
   - Update `tests/test_security_headers.py` to assert `'unsafe-inline'` is absent from `script-src` and `style-src-elem`.

---

## 3. Firestore Security Rules Audit (`firebase_cfg/firestore.rules`)

`firebase_cfg/firestore.rules` enforces a strict **default-deny, fail-closed** posture (`rules_version = '2'`):

- **Default deny catch-all**: `match /{document=**} { allow read, write: if false; }` sits at the end of the file; no `allow ...: if true` rule exists anywhere.
- **Identity anchoring**: Every client-accessible path is gated on `request.auth != null && request.auth.uid != null` (`signedIn()`, `isUser(uid)`, `ownsIncoming()`, `ownsExisting()`, `ownsMultiUser()`).
- **Credential vault isolation**: `/users/{userId}/tokens/{provider}` is unconditionally denied (`allow read, write: if false;`), and **no recursive wildcard** (`/users/{userId}/{doc=**}`) exists under `/users/`. Unknown subcollections under `/users/{userId}/{otherSubcollection}/{docId}` are also explicitly denied.
- **Backend-only derived & telemetry collections**: Client writes are unconditionally denied (`allow write: if false;`) on `/almanac/{userId}`, `/scrobbles/{scrobbleId}`, `/track_catalog/{catalogId}`, `/scrobble_summaries/{summaryId}`, and `/_healthcheck/{docId}` (`allow read, write: if false;`).
- **Schema & abuse guards**:
  - `/users/{userId}` enforces field allow-lists (`hasOnly`), immutable `uid`/`created_at`, bounded string lengths, server timestamps, bounded `forge_count`, and `allow delete: if false`.
  - `/forges/{playlistId}` enforces `public == false` at create time, explicit `resource.data.public is bool && resource.data.public == true` for public reads, `tracks.size() <= 60` (matching `MAX_TRACKS_PER_FORGE` in `backend/app/almanac/firestore_store.py`), and restricts updates to `['public', 'updated_at']`.
  - `/feedback/{feedbackId}` is append-only (`allow update, delete: if false`) with strict enum validation (`signal in ['loved', 'skipped']`).

> **Admin SDK reminder**: The Python backend uses the Firebase Admin SDK, which bypasses Firestore security rules by design. Server-side ownership checks in `backend/app/identity.py` and `backend/app/almanac/` are therefore load-bearing (see [`docs/TENANCY_AUDIT.md`](./TENANCY_AUDIT.md)).

---

## 4. `@firebase/rules-unit-testing` Emulator Setup

While `tests/test_security_headers.py` and `tests/test_platform.py` perform fast offline static audits of `firebase_cfg/firestore.rules` in Python CI without requiring a JVM, full behavioral verification of CEL expressions should be run against the Firestore Emulator using `@firebase/rules-unit-testing`.

`firebase_cfg/firebase.json` already configures the Emulator Suite:
- Auth emulator: `127.0.0.1:9099`
- Firestore emulator: `127.0.0.1:8080`
- Hosting emulator: `127.0.0.1:5000`
- `singleProjectMode: true`

### 4.1 Prerequisites

- Node.js 20+
- Java 21+ (for `firebase-tools@14`) or Java 25+ (for latest `firebase-tools`, required by the Firestore Emulator)
- Firebase CLI (`npm install -g firebase-tools` or `npx firebase-tools@14` on Java 21)

### 4.2 Committed Test Harness (`firebase_cfg/rules-tests/`)

The repository includes an executable `@firebase/rules-unit-testing` suite powered by Node's built-in test runner (`node:test` + `node:assert/strict`) — no extra test-runner dependency required:

- [`firebase_cfg/rules-tests/package.json`](../firebase_cfg/rules-tests/package.json) — ESM package declaring `@firebase/rules-unit-testing` and `firebase` devDependencies and `"test": "node --test firestore.rules.test.mjs"`.
- [`firebase_cfg/rules-tests/firestore.rules.test.mjs`](../firebase_cfg/rules-tests/firestore.rules.test.mjs) — loads `firebase_cfg/firestore.rules` directly and verifies unauthenticated default deny, fallback catch-all deny, cross-tenant (`alice` vs `bob`) isolation, owner create/read/update/immutability rules, `users/{uid}/tokens/{provider}` and unknown-subcollection lockouts, explicit `forges` `public == true` read-only exemption, append-only `feedback` enum validation, and server-only write denials across `almanac`, `scrobbles`, `track_catalog`, `scrobble_summaries`, and `_healthcheck`.
- [`firebase_cfg/rules-tests/README.md`](../firebase_cfg/rules-tests/README.md) — quick installation and execution guide.

Install dependencies from the repository root:

```bash
npm --prefix firebase_cfg/rules-tests install
```

### 4.3 Running Against the Emulator

Run from the repository root using `firebase_cfg/firebase.json`:

```bash
firebase emulators:exec --only firestore --config firebase_cfg/firebase.json "npm --prefix firebase_cfg/rules-tests test"
```

---

## 5. Automated Offline Verification

Run the Python security-header, static rules audit, and rules-harness structure suite locally (no emulator or network required):

```bash
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run --extra dev pytest -q tests/test_security_headers.py tests/test_rules_harness_structure.py tests/test_platform.py
```
