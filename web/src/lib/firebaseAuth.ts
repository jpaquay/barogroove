// Lazy Firebase Auth loader.
// Keeps firebase/app and firebase/auth completely out of the initial Stage bundle;
// loaded via dynamic import() only when the user opens SETUP or already has a persisted session.

export interface AuthSnapshot {
  uid: string | null;
  email: string | null;
  displayName: string | null;
  photoURL: string | null;
  configured: boolean;
}

interface FirebaseCfg {
  apiKey?: string;
  authDomain?: string;
  projectId?: string;
  storageBucket?: string;
  messagingSenderId?: string;
  appId?: string;
}

let cachedAuth: import('firebase/auth').Auth | null = null;
let cachedConfig: FirebaseCfg | null = null;

async function resolveFirebaseConfig(): Promise<FirebaseCfg | null> {
  if (cachedConfig) return cachedConfig;

  const winCfg = (window as unknown as Record<string, unknown>).BAROGROOVE_FIREBASE_WEB_CONFIG;
  if (winCfg && typeof winCfg === 'object') {
    const c = winCfg as FirebaseCfg;
    if (c.apiKey && !c.apiKey.includes('REPLACE_ME')) {
      cachedConfig = c;
      return c;
    }
  }

  const tag = document.getElementById('bg-firebase-cfg');
  if (tag?.textContent) {
    try {
      const parsed = JSON.parse(tag.textContent) as FirebaseCfg;
      if (parsed.apiKey && !parsed.apiKey.includes('REPLACE_ME')) {
        cachedConfig = parsed;
        return parsed;
      }
    } catch {
      // ignore empty/malformed placeholder
    }
  }

  try {
    const res = await fetch('/__/firebase/init.json', { cache: 'no-store' });
    if (res.ok) {
      const auto = (await res.json()) as FirebaseCfg;
      if (auto.apiKey) {
        cachedConfig = auto;
        return auto;
      }
    }
  } catch {
    // local dev without Firebase Hosting auto-init
  }
  return null;
}

async function ensureAuth(): Promise<import('firebase/auth').Auth | null> {
  if (cachedAuth) return cachedAuth;
  const cfg = await resolveFirebaseConfig();
  if (!cfg) return null;

  const [{ getApp, getApps, initializeApp }, { getAuth }] = await Promise.all([
    import('firebase/app'),
    import('firebase/auth'),
  ]);
  const app = getApps().length > 0 ? getApp() : initializeApp(cfg);
  cachedAuth = getAuth(app);
  return cachedAuth;
}

export async function subscribeAuth(
  onChange: (snap: AuthSnapshot) => void
): Promise<() => void> {
  const auth = await ensureAuth();
  if (!auth) {
    onChange({ uid: null, email: null, displayName: null, photoURL: null, configured: false });
    return () => {};
  }
  const { onAuthStateChanged } = await import('firebase/auth');
  return onAuthStateChanged(auth, (user) => {
    onChange({
      uid: user?.uid ?? null,
      email: user?.email ?? null,
      displayName: user?.displayName ?? null,
      photoURL: user?.photoURL ?? null,
      configured: true,
    });
  });
}

export async function getIdTokenOrNull(): Promise<string | null> {
  const auth = cachedAuth;
  if (!auth?.currentUser) return null;
  try {
    return await auth.currentUser.getIdToken();
  } catch {
    return null;
  }
}

export async function signInWithGoogle(): Promise<AuthSnapshot> {
  const auth = await ensureAuth();
  if (!auth) {
    throw new Error('Firebase Web Auth is not configured on this origin.');
  }
  const { GoogleAuthProvider, signInWithPopup, signInWithRedirect } = await import('firebase/auth');
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: 'select_account' });
  try {
    const cred = await signInWithPopup(auth, provider);
    return {
      uid: cred.user.uid,
      email: cred.user.email,
      displayName: cred.user.displayName,
      photoURL: cred.user.photoURL,
      configured: true,
    };
  } catch (err) {
    const code = (err as { code?: string })?.code ?? '';
    if (code === 'auth/popup-blocked') {
      await signInWithRedirect(auth, provider);
    }
    throw err;
  }
}

export async function signOutGoogle(): Promise<void> {
  if (!cachedAuth) return;
  const { signOut } = await import('firebase/auth');
  await signOut(cachedAuth);
}
