// Executable Firestore Security Rules unit-test suite for Barogroove.
// Runs via Node's built-in test runner against the Firestore Emulator:
//   firebase emulators:exec --only firestore --config firebase_cfg/firebase.json \
//     "npm --prefix firebase_cfg/rules-tests test"
//
// Coverage mirrors every match block in firebase_cfg/firestore.rules:
//   - users/{userId}
//   - users/{userId}/tokens/{provider}
//   - users/{userId}/{otherSubcollection}/{docId}
//   - forges/{playlistId}
//   - feedback/{feedbackId}
//   - almanac/{userId}
//   - scrobbles/{scrobbleId}
//   - track_catalog/{catalogId}
//   - scrobble_summaries/{summaryId}
//   - _healthcheck/{docId}
//   - /{document=**} (default deny catch-all)

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, before, beforeEach, describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  assertFails,
  assertSucceeds,
  initializeTestEnvironment,
} from "@firebase/rules-unit-testing";
import {
  Timestamp,
  collection,
  deleteDoc,
  doc,
  getDoc,
  getDocs,
  serverTimestamp,
  setDoc,
  updateDoc,
} from "firebase/firestore";

const PROJECT_ID = "barogroove-rules-test";
const RULES_PATH = fileURLToPath(new URL("../firestore.rules", import.meta.url));
const BEFORE_CUTOFF = Timestamp.fromDate(new Date("2023-12-31T23:59:59Z"));
const FUTURE_TIMESTAMP = Timestamp.fromDate(new Date("2099-01-01T00:00:00Z"));

function parseEmulatorHost() {
  const raw = process.env.FIRESTORE_EMULATOR_HOST;
  if (!raw) {
    return { host: "127.0.0.1", port: 8080 };
  }
  const idx = raw.lastIndexOf(":");
  if (idx === -1) {
    return { host: raw, port: 8080 };
  }
  const port = Number.parseInt(raw.slice(idx + 1), 10);
  return {
    host: raw.slice(0, idx),
    port: Number.isFinite(port) ? port : 8080,
  };
}

/** @type {import("@firebase/rules-unit-testing").RulesTestEnvironment} */
let testEnv;

before(async () => {
  const { host, port } = parseEmulatorHost();
  testEnv = await initializeTestEnvironment({
    projectId: PROJECT_ID,
    firestore: {
      host,
      port,
      rules: readFileSync(RULES_PATH, "utf8"),
    },
  });
});

beforeEach(async () => {
  await testEnv.clearFirestore();
});

after(async () => {
  if (testEnv) {
    await testEnv.cleanup();
  }
});

function anonDb() {
  return testEnv.unauthenticatedContext().firestore();
}

function userDb(uid) {
  return testEnv.authenticatedContext(uid).firestore();
}

async function seed(path, data) {
  await testEnv.withSecurityRulesDisabled(async (ctx) => {
    await setDoc(doc(ctx.firestore(), path), data);
  });
}

function validUserDoc(uid, overrides = {}) {
  return {
    uid,
    email: `${uid}@example.com`,
    display_name: `Listener ${uid}`,
    photo_url: "https://example.com/avatar.png",
    provider: "google.com",
    created_at: serverTimestamp(),
    ...overrides,
  };
}

function validForgeDoc(playlistId, userId, overrides = {}) {
  return {
    id: playlistId,
    user_id: userId,
    title: "Barometric Drift",
    subtitle: "Falling pressure, low brass",
    theme_id: "falling",
    genre_id: "ambient",
    tracks: [{ key: "artist::track-1", title: "Track 1" }],
    public: false,
    created_at: serverTimestamp(),
    ...overrides,
  };
}

function validFeedbackDoc(userId, overrides = {}) {
  return {
    user_id: userId,
    playlist_id: "forge-1",
    track_key: "artist::track-1",
    signal: "loved",
    created_at: serverTimestamp(),
    ...overrides,
  };
}

describe("default deny and unauthenticated posture", () => {
  it("denies unauthenticated reads and writes across all private and unknown collections", async () => {
    const anon = anonDb();

    await seed("users/alice", validUserDoc("alice"));
    await seed("users/alice/tokens/spotify", { refresh_token: "sealed" });
    await seed("users/alice/notes/n1", { body: "private" });
    await seed("forges/private-1", validForgeDoc("private-1", "alice"));
    await seed("feedback/fb-1", validFeedbackDoc("alice"));
    await seed("almanac/alice", { user_id: "alice", delta: { values: [] } });
    await seed("scrobbles/s-1", { user_id: "alice", artist: "Artist" });
    await seed("track_catalog/t-1", { user_id: "alice", title: "Track" });
    await seed("scrobble_summaries/sum-1", { user_id: "alice", total: 1 });
    await seed("_healthcheck/probe", { ok: true });
    await seed("unknown_collection/doc-1", { secret: "hidden" });

    const deniedPaths = [
      "users/alice",
      "users/alice/tokens/spotify",
      "users/alice/notes/n1",
      "forges/private-1",
      "feedback/fb-1",
      "almanac/alice",
      "scrobbles/s-1",
      "track_catalog/t-1",
      "scrobble_summaries/sum-1",
      "_healthcheck/probe",
      "unknown_collection/doc-1",
      "unmapped/deep/nested/doc",
    ];

    for (const path of deniedPaths) {
      await assertFails(getDoc(doc(anon, path)));
      await assertFails(setDoc(doc(anon, path), { tampered: true }));
    }
  });

  it("denies authenticated access to fallback catch-all unknown paths", async () => {
    const alice = userDb("alice");
    await seed("future_collection/doc-1", { user_id: "alice" });

    await assertFails(getDoc(doc(alice, "future_collection/doc-1")));
    await assertFails(setDoc(doc(alice, "future_collection/doc-2"), { user_id: "alice" }));
    await assertFails(getDoc(doc(alice, "a/b/c/d")));
    await assertFails(setDoc(doc(alice, "a/b/c/d"), { user_id: "alice" }));
  });
});

describe("users/{userId}", () => {
  it("allows owner create and read with valid allow-listed fields", async () => {
    const alice = userDb("alice");
    const ref = doc(alice, "users/alice");

    await assertSucceeds(setDoc(ref, validUserDoc("alice")));
    const snap = await assertSucceeds(getDoc(ref));
    assert.equal(snap.data()?.uid, "alice");
  });

  it("denies cross-tenant read, create, update, and delete", async () => {
    await seed("users/bob", validUserDoc("bob"));
    const alice = userDb("alice");

    await assertFails(getDoc(doc(alice, "users/bob")));
    await assertFails(setDoc(doc(alice, "users/carol"), validUserDoc("carol")));
    await assertFails(
      updateDoc(doc(alice, "users/bob"), {
        display_name: "hijacked",
        updated_at: serverTimestamp(),
      }),
    );
    await assertFails(deleteDoc(doc(alice, "users/bob")));
  });

  it("enforces schema allow-list, uid match, string bounds, and timestamp bounds on create", async () => {
    const alice = userDb("alice");
    const ref = doc(alice, "users/alice");

    await assertFails(setDoc(ref, validUserDoc("alice", { uid: "bob" })));
    await assertFails(setDoc(ref, validUserDoc("alice", { extra_field: "nope" })));
    await assertFails(setDoc(ref, validUserDoc("alice", { email: "a".repeat(321) })));
    await assertFails(setDoc(ref, validUserDoc("alice", { display_name: "a".repeat(257) })));
    await assertFails(setDoc(ref, validUserDoc("alice", { photo_url: "a".repeat(2049) })));
    await assertFails(setDoc(ref, validUserDoc("alice", { provider: "a".repeat(65) })));
    await assertFails(setDoc(ref, validUserDoc("alice", { created_at: BEFORE_CUTOFF })));
    await assertFails(setDoc(ref, validUserDoc("alice", { created_at: FUTURE_TIMESTAMP })));
  });

  it("enforces immutability, updated_at server timestamp, forge_count bounds, and denies delete on owner", async () => {
    await seed("users/alice", {
      uid: "alice",
      email: "alice@example.com",
      display_name: "Alice",
      created_at: Timestamp.fromDate(new Date("2025-01-15T12:00:00Z")),
      forge_count: 3,
    });
    const alice = userDb("alice");
    const ref = doc(alice, "users/alice");

    // Missing or invalid updated_at must fail before updated_at exists on the doc.
    await assertFails(updateDoc(ref, { display_name: "No timestamp" }));
    await assertFails(updateDoc(ref, { display_name: "Old", updated_at: BEFORE_CUTOFF }));

    await assertSucceeds(
      updateDoc(ref, {
        display_name: "Alice Updated",
        forge_count: 4,
        updated_at: serverTimestamp(),
      }),
    );

    // Immutable uid and created_at
    await assertFails(updateDoc(ref, { uid: "bob", updated_at: serverTimestamp() }));
    await assertFails(
      updateDoc(ref, {
        created_at: Timestamp.fromDate(new Date("2025-02-01T00:00:00Z")),
        updated_at: serverTimestamp(),
      }),
    );
    // Unknown field, oversized string, and out-of-range forge_count
    await assertFails(updateDoc(ref, { admin: true, updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { email: "x".repeat(321), updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { forge_count: -1, updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { forge_count: 1000001, updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { forge_count: "4", updated_at: serverTimestamp() }));
    // Owner delete is forbidden (account lifecycle is backend-only)
    await assertFails(deleteDoc(ref));
  });
});

describe("users/{userId}/tokens/{provider} and unknown subcollections", () => {
  it("blocks all client access to tokens subcollection even for the owner", async () => {
    await seed("users/alice/tokens/spotify", { refresh_token: "sealed" });
    await seed("users/alice/tokens/lastfm", { session_key: "sealed" });
    const alice = userDb("alice");
    const bob = userDb("bob");

    await assertFails(getDoc(doc(alice, "users/alice/tokens/spotify")));
    await assertFails(getDocs(collection(alice, "users/alice/tokens")));
    await assertFails(setDoc(doc(alice, "users/alice/tokens/spotify"), { refresh_token: "forged" }));
    await assertFails(updateDoc(doc(alice, "users/alice/tokens/spotify"), { refresh_token: "forged" }));
    await assertFails(deleteDoc(doc(alice, "users/alice/tokens/spotify")));
    await assertFails(getDoc(doc(bob, "users/alice/tokens/lastfm")));
  });

  it("blocks all client access to arbitrary subcollections under users/{userId}", async () => {
    await seed("users/alice/secrets/s1", { value: "hidden" });
    const alice = userDb("alice");

    await assertFails(getDoc(doc(alice, "users/alice/secrets/s1")));
    await assertFails(setDoc(doc(alice, "users/alice/secrets/s2"), { value: "x" }));
    await assertFails(deleteDoc(doc(alice, "users/alice/secrets/s1")));
  });
});

describe("forges/{playlistId}", () => {
  it("enforces owner-only reads on private forges and explicit public == true exemption", async () => {
    await seed("forges/private-1", validForgeDoc("private-1", "bob", { public: false }));
    await seed("forges/public-1", validForgeDoc("public-1", "bob", { public: true }));
    await seed("forges/string-public", validForgeDoc("string-public", "bob", { public: "true" }));

    const bob = userDb("bob");
    const alice = userDb("alice");
    const anon = anonDb();

    await assertSucceeds(getDoc(doc(bob, "forges/private-1")));
    await assertFails(getDoc(doc(alice, "forges/private-1")));
    await assertFails(getDoc(doc(anon, "forges/private-1")));

    // Non-boolean public flag must stay denied for non-owners.
    await assertFails(getDoc(doc(alice, "forges/string-public")));
    await assertFails(getDoc(doc(anon, "forges/string-public")));

    // Explicit boolean public == true grants read-only access to anyone.
    await assertSucceeds(getDoc(doc(alice, "forges/public-1")));
    await assertSucceeds(getDoc(doc(anon, "forges/public-1")));
    await assertFails(
      updateDoc(doc(alice, "forges/public-1"), { public: false, updated_at: serverTimestamp() }),
    );
    await assertFails(
      updateDoc(doc(anon, "forges/public-1"), { public: false, updated_at: serverTimestamp() }),
    );
    await assertFails(deleteDoc(doc(alice, "forges/public-1")));
    await assertFails(deleteDoc(doc(anon, "forges/public-1")));
  });

  it("validates forge create constraints (ownership, id match, tracks cap, public == false, timestamp)", async () => {
    const alice = userDb("alice");

    await assertSucceeds(setDoc(doc(alice, "forges/forge-ok"), validForgeDoc("forge-ok", "alice")));

    // Spoofed user_id
    await assertFails(setDoc(doc(alice, "forges/forge-spoof"), validForgeDoc("forge-spoof", "bob")));
    // Mismatched document id vs id field
    await assertFails(setDoc(doc(alice, "forges/forge-id"), validForgeDoc("other-id", "alice")));
    // Oversized title
    await assertFails(
      setDoc(doc(alice, "forges/forge-title"), validForgeDoc("forge-title", "alice", { title: "t".repeat(301) })),
    );
    // Tracks array exceeding 60-track limit
    const tooManyTracks = Array.from({ length: 61 }, (_, i) => ({ key: `t-${i}` }));
    await assertFails(
      setDoc(doc(alice, "forges/forge-61"), validForgeDoc("forge-61", "alice", { tracks: tooManyTracks })),
    );
    // Sharing on create is denied; public must be explicitly false.
    await assertFails(
      setDoc(doc(alice, "forges/forge-pub"), validForgeDoc("forge-pub", "alice", { public: true })),
    );
    const missingPublic = validForgeDoc("forge-nopub", "alice");
    delete missingPublic.public;
    await assertFails(setDoc(doc(alice, "forges/forge-nopub"), missingPublic));
    // Timestamp bounds
    await assertFails(
      setDoc(
        doc(alice, "forges/forge-old"),
        validForgeDoc("forge-old", "alice", { created_at: BEFORE_CUTOFF }),
      ),
    );
  });

  it("allows owners to toggle public flag only and delete their own forge", async () => {
    await seed("forges/forge-1", validForgeDoc("forge-1", "alice", { public: false }));
    const alice = userDb("alice");
    const ref = doc(alice, "forges/forge-1");

    // Missing updated_at on a document without updated_at must fail.
    await assertFails(updateDoc(ref, { public: true }));

    await assertSucceeds(updateDoc(ref, { public: true, updated_at: serverTimestamp() }));

    // Rewriting frozen history fields or user_id is denied.
    await assertFails(updateDoc(ref, { title: "Rewritten", updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { tracks: [], updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { user_id: "bob", updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { public: "yes", updated_at: serverTimestamp() }));
    await assertFails(updateDoc(ref, { public: false, updated_at: BEFORE_CUTOFF }));

    await assertSucceeds(deleteDoc(ref));
  });
});

describe("feedback/{feedbackId}", () => {
  it("allows owner append-only create/read with strict signal enum and blocks updates/deletes", async () => {
    const alice = userDb("alice");
    const bob = userDb("bob");
    const lovedRef = doc(alice, "feedback/fb-loved");
    const skippedRef = doc(alice, "feedback/fb-skipped");

    await assertSucceeds(setDoc(lovedRef, validFeedbackDoc("alice", { signal: "loved" })));
    await assertSucceeds(setDoc(skippedRef, validFeedbackDoc("alice", { signal: "skipped" })));
    await assertSucceeds(getDoc(lovedRef));

    // Cross-tenant read and spoofed create are denied.
    await assertFails(getDoc(doc(bob, "feedback/fb-loved")));
    await assertFails(setDoc(doc(bob, "feedback/fb-spoof"), validFeedbackDoc("alice")));

    // Invalid signal enum, extra keys, oversized strings, and bad timestamps are denied.
    await assertFails(setDoc(doc(alice, "feedback/fb-bad"), validFeedbackDoc("alice", { signal: "meh" })));
    await assertFails(setDoc(doc(alice, "feedback/fb-extra"), validFeedbackDoc("alice", { note: "x" })));
    await assertFails(
      setDoc(
        doc(alice, "feedback/fb-long-pl"),
        validFeedbackDoc("alice", { playlist_id: "p".repeat(201) }),
      ),
    );
    await assertFails(
      setDoc(
        doc(alice, "feedback/fb-long-key"),
        validFeedbackDoc("alice", { track_key: "k".repeat(513) }),
      ),
    );
    await assertFails(
      setDoc(doc(alice, "feedback/fb-old"), validFeedbackDoc("alice", { created_at: BEFORE_CUTOFF })),
    );

    // Append-only: neither owner nor others may update or delete.
    await assertFails(updateDoc(lovedRef, { signal: "skipped" }));
    await assertFails(deleteDoc(lovedRef));
    await assertFails(deleteDoc(doc(bob, "feedback/fb-loved")));
  });
});

describe("almanac/{userId}", () => {
  it("allows owner read only when user_id matches and blocks all client writes", async () => {
    await seed("almanac/alice", { user_id: "alice", delta: { values: new Array(63).fill(0) } });
    await seed("almanac/bob", { user_id: "bob", delta: { values: new Array(63).fill(0) } });
    await seed("almanac/mismatched", { user_id: "alice", delta: { values: new Array(63).fill(0) } });

    const alice = userDb("alice");
    const bob = userDb("bob");
    const mismatched = userDb("mismatched");

    await assertSucceeds(getDoc(doc(alice, "almanac/alice")));
    await assertFails(getDoc(doc(alice, "almanac/bob")));
    await assertFails(getDoc(doc(mismatched, "almanac/mismatched")));

    await assertFails(setDoc(doc(alice, "almanac/alice"), { user_id: "alice", delta: { values: [] } }));
    await assertFails(updateDoc(doc(alice, "almanac/alice"), { delta: { values: [] } }));
    await assertFails(deleteDoc(doc(alice, "almanac/alice")));
    await assertFails(setDoc(doc(bob, "almanac/alice"), { user_id: "alice" }));
  });
});

describe("server-only multi-user collections (scrobbles, track_catalog, scrobble_summaries)", () => {
  const collections = ["scrobbles", "track_catalog", "scrobble_summaries"];

  for (const name of collections) {
    it(`${name}: allows owner read via user_id or user_ids and denies cross-tenant reads and all client writes`, async () => {
      await seed(`${name}/by-uid`, { user_id: "alice", marker: 1 });
      await seed(`${name}/by-multi`, { user_ids: ["alice", "alice-alt"], marker: 2 });

      const alice = userDb("alice");
      const aliceAlt = userDb("alice-alt");
      const bob = userDb("bob");

      await assertSucceeds(getDoc(doc(alice, `${name}/by-uid`)));
      await assertSucceeds(getDoc(doc(alice, `${name}/by-multi`)));
      await assertSucceeds(getDoc(doc(aliceAlt, `${name}/by-multi`)));

      await assertFails(getDoc(doc(bob, `${name}/by-uid`)));
      await assertFails(getDoc(doc(bob, `${name}/by-multi`)));

      await assertFails(setDoc(doc(alice, `${name}/new-doc`), { user_id: "alice" }));
      await assertFails(updateDoc(doc(alice, `${name}/by-uid`), { marker: 99 }));
      await assertFails(deleteDoc(doc(alice, `${name}/by-uid`)));
    });
  }
});

describe("_healthcheck/{docId}", () => {
  it("denies all client reads and writes even for authenticated users", async () => {
    await seed("_healthcheck/probe", { ok: true });
    const alice = userDb("alice");

    await assertFails(getDoc(doc(alice, "_healthcheck/probe")));
    await assertFails(setDoc(doc(alice, "_healthcheck/probe"), { ok: false }));
    await assertFails(updateDoc(doc(alice, "_healthcheck/probe"), { ok: false }));
    await assertFails(deleteDoc(doc(alice, "_healthcheck/probe")));
  });
});
