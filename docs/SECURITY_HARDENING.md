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
- Java 17+ (required by the Firestore Emulator)
- Firebase CLI (`npm install -g firebase-tools` or `npx firebase-tools`)

### 4.2 Local Test Harness Setup

Initialize a dedicated rules test workspace (e.g., `firebase_cfg/rules-tests/`):

```bash
mkdir -p firebase_cfg/rules-tests && cd firebase_cfg/rules-tests
npm init -y
npm install --save-dev @firebase/rules-unit-testing firebase vitest
```

Create `firebase_cfg/rules-tests/firestore.rules.test.mjs`:

```javascript
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterAll, beforeAll, beforeEach, describe, it } from "vitest";
import {
  assertFails,
  assertSucceeds,
  initializeTestEnvironment,
} from "@firebase/rules-unit-testing";
import {
  deleteDoc,
  doc,
  getDoc,
  serverTimestamp,
  setDoc,
  updateDoc,
} from "firebase/firestore";

const PROJECT_ID = "barogroove-project";
let testEnv;

beforeAll(async () => {
  testEnv = await initializeTestEnvironment({
    projectId: PROJECT_ID,
    firestore: {
      host: "127.0.0.1",
      port: 8080,
      rules: readFileSync(resolve("..", "firestore.rules"), "utf8"),
    },
  });
});

beforeEach(async () => {
  await testEnv.clearFirestore();
});

afterAll(async () => {
  await testEnv.cleanup();
});

describe("Barogroove firestore.rules", () => {
  it("denies unauthenticated access to user profiles and unknown collections", async () => {
    const anon = testEnv.unauthenticatedContext().firestore();
    await assertFails(getDoc(doc(anon, "users/alice")));
    await assertFails(getDoc(doc(anon, "unknown_collection/doc1")));
    await assertFails(getDoc(doc(anon, "_healthcheck/probe")));
  });

  it("blocks all client access to users/{uid}/tokens/{provider}, even for the owner", async () => {
    const alice = testEnv.authenticatedContext("alice").firestore();
    await assertFails(getDoc(doc(alice, "users/alice/tokens/spotify")));
    await assertFails(
      setDoc(doc(alice, "users/alice/tokens/spotify"), { token: "forged" })
    );
  });

  it("prevents cross-user reads and writes on users/{uid}", async () => {
    await testEnv.withSecurityRulesDisabled(async (ctx) => {
      await setDoc(doc(ctx.firestore(), "users/bob"), {
        uid: "bob",
        email: "bob@example.com",
      });
    });
    const alice = testEnv.authenticatedContext("alice").firestore();
    await assertFails(getDoc(doc(alice, "users/bob")));
    await assertFails(updateDoc(doc(alice, "users/bob"), { display_name: "pwned" }));
  });

  it("enforces owner-only private forges and explicit public: true sharing", async () => {
    await testEnv.withSecurityRulesDisabled(async (ctx) => {
      await setDoc(doc(ctx.firestore(), "forges/private-1"), {
        id: "private-1",
        user_id: "bob",
        title: "Private Set",
        tracks: [],
        public: false,
      });
      await setDoc(doc(ctx.firestore(), "forges/public-1"), {
        id: "public-1",
        user_id: "bob",
        title: "Public Set",
        tracks: [],
        public: true,
      });
    });
    const alice = testEnv.authenticatedContext("alice").firestore();
    await assertFails(getDoc(doc(alice, "forges/private-1")));
    await assertSucceeds(getDoc(doc(alice, "forges/public-1")));
  });

  it("enforces append-only feedback with strict signal enum", async () => {
    const alice = testEnv.authenticatedContext("alice").firestore();
    const ref = doc(alice, "feedback/fb-1");
    await assertFails(
      setDoc(ref, {
        user_id: "alice",
        playlist_id: "pl-1",
        track_key: "artist::track",
        signal: "invalid_signal",
        created_at: serverTimestamp(),
      })
    );
    await assertSucceeds(
      setDoc(ref, {
        user_id: "alice",
        playlist_id: "pl-1",
        track_key: "artist::track",
        signal: "loved",
        created_at: serverTimestamp(),
      })
    );
    await assertFails(updateDoc(ref, { signal: "skipped" }));
    await assertFails(deleteDoc(ref));
  });

  it("blocks client writes to backend-derived almanac/{uid} and scrobbles/{id}", async () => {
    const alice = testEnv.authenticatedContext("alice").firestore();
    await assertFails(
      setDoc(doc(alice, "almanac/alice"), { user_id: "alice", delta: [] })
    );
    await assertFails(
      setDoc(doc(alice, "scrobbles/s-1"), { user_id: "alice" })
    );
  });
});
```

### 4.3 Running Against the Emulator

Run from `firebase_cfg/` so Firebase picks up `firebase_cfg/firebase.json`:

```bash
cd firebase_cfg
firebase emulators:exec --only firestore --project barogroove-project \
  "npm --prefix rules-tests exec vitest -- run"
```

---

## 5. Automated Offline Verification

Run the Python security-header and static rules audit suite locally (no emulator or network required):

```bash
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run --extra dev pytest -q tests/test_security_headers.py tests/test_platform.py
```
