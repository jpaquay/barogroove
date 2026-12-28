import {
  api,
  getSpotifyScopeState,
  type ForecastPayload,
  type Geocache,
  type GenreItem,
  type PairStatusResponse,
  type Playlist,
  type SimulateResponse,
  type SkyPayload,
  type ThemeItem,
} from './api';
import { getIdTokenOrNull, subscribeAuth, type AuthSnapshot } from './firebaseAuth';
import { LOCALES, normalizeLocale, type LocaleCode, type Strings } from './l10n';
import { previewPlayer } from './audio/player';
import { barometerDetentBucket, skySynth, trendNormToHpa } from './audio/skySynth';

export type ActiveView = 'stage' | 'almanac' | 'ops';
export type ThemePreference = 'system' | 'daylight' | 'helium' | 'volt' | 'cyber' | 'dark' | 'light';
export type StudioPalette = 'daylight' | 'helium' | 'volt' | 'cyber';

const PALETTE_CYCLE: StudioPalette[] = ['daylight', 'helium', 'volt', 'cyber'];

export interface SavedOfflineDeck {
  id: string;
  title: string;
  theme_id: string;
  genre_id: string;
  saved_at: string;
  tracks: Array<{ title: string; artist: string; why: string }>;
}

const OFFLINE_DECKS_KEY = 'barogroove.offline_decks.v1';
const SKY_SWR_KEY = 'barogroove.sky_swr.v1';
const SKY_SWR_TTL_MS = 2 * 60 * 60 * 1000;
const LOCALE_KEY = 'barogroove.locale.v1';
const THEME_PREF_KEY = 'barogroove.theme.v1';
export const AUTH_HINT_KEY = 'bg.auth_hint';
const SIMULATE_DEBOUNCE_MS = 140;

function readAuthHint(): boolean {
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem(AUTH_HINT_KEY) === '1';
  } catch {
    return false;
  }
}

function writeAuthHint(signedIn: boolean): void {
  try {
    if (typeof localStorage === 'undefined') return;
    if (signedIn) localStorage.setItem(AUTH_HINT_KEY, '1');
    else localStorage.removeItem(AUTH_HINT_KEY);
  } catch {
    // ignore storage errors
  }
}

export function resolveInitialRoute(loc: Location): {
  view: ActiveView;
  scenario: string | null;
  geocacheId: string | null;
  openSettings: boolean;
} {
  const q = new URLSearchParams(loc.search);
  const openSettings =
    q.get('repair') === 'spotify' || q.get('setup') === '1' || q.get('paired') === 'spotify';
  if (loc.pathname.startsWith('/ops')) {
    return { view: 'ops', scenario: null, geocacheId: null, openSettings };
  }
  const rawView = (q.get('view') || q.get('screen') || '').trim().toLowerCase();
  const view: ActiveView =
    rawView === 'almanac' || rawView === 'dataviz' ? 'almanac' : 'stage';

  const rawScenario = (q.get('scenario') || '').trim().toLowerCase();
  const scenarioMap: Record<string, string> = {
    falling: 'front_collapse',
    front_collapse: 'front_collapse',
    'front-collapse': 'front_collapse',
    rising: 'ridge_building',
    ridge_building: 'ridge_building',
    'ridge-building': 'ridge_building',
    steady: 'flat_grey',
    flat_grey: 'flat_grey',
    'flat-grey': 'flat_grey',
    heatwave_evening: 'heatwave_evening',
    'heatwave-evening': 'heatwave_evening',
    first_frost: 'first_frost',
    'first-frost': 'first_frost',
  };
  const scenario = scenarioMap[rawScenario] ?? null;
  const geocacheId = q.get('geocache') || q.get('geocache_id') || null;
  return { view, scenario, geocacheId, openSettings };
}

class BarogrooveStore {
  view = $state<ActiveView>('stage');
  settingsOpen = $state(false);
  advisorOpen = $state(false);
  discoverOpen = $state(false);
  lastVoteNotice = $state<string | null>(null);
  loadingStage = $state(true);
  forging = $state(false);
  simulating = $state(false);
  errorBanner = $state<string | null>(null);

  locale = $state<LocaleCode>('en');
  themePref = $state<ThemePreference>('system');
  skyAudioEnabled = $state(false);
  hapticsEnabled = $state(true);

  sky = $state<SkyPayload | null>(null);
  forecast = $state<ForecastPayload | null>(null);
  geocache = $state<Geocache | null>(null);
  geocaches = $state<Geocache[]>([]);
  themes = $state<ThemeItem[]>([]);
  genres = $state<GenreItem[]>([]);
  suggestedThemeId = $state<string>('petrichor');

  selectedThemeId = $state<string>('petrichor');
  selectedGenreId = $state<string>('any');
  activeScenario = $state<string | null>(null);
  isSimulated = $state<boolean>(false);

  // Interactive barometer + timed setlist state
  skySliders = $state<Record<string, number>>({
    pressure_trend_6h: 0,
    pressure_norm_deviation: 0,
    temp_norm_deviation: 0,
    sun_elevation: 0.2,
    golden_hour_proximity: 0,
    gust_variance: 0.2,
    cloud_depth: 0.5,
    precip_intensity: 0,
    daylight_delta: 0,
  });
  simResult = $state<SimulateResponse | null>(null);
  durationMin = $state<number | null>(null);
  frontEtaMin = $state<number | null>(null);

  playlist = $state<Playlist | null>(null);
  feedbackMap = $state<Record<string, 'loved' | 'skipped'>>({});
  offlineDecks = $state<SavedOfflineDeck[]>([]);

  auth = $state<AuthSnapshot>({
    uid: null,
    email: null,
    displayName: null,
    photoURL: null,
    configured: false,
  });
  pairStatus = $state<PairStatusResponse | null>(null);

  private simTimer: ReturnType<typeof setTimeout> | null = null;
  private simAbort: AbortController | null = null;
  private stageAbort: AbortController | null = null;
  private authSubPromise: Promise<void> | null = null;
  private lastBucket = 3;

  t = $derived<Strings>(LOCALES[this.locale]);
  spotifyNeedsRepair = $derived(getSpotifyScopeState(this.pairStatus).needsRepair);

  ensureAuthSubscribed(): Promise<void> {
    if (typeof window === 'undefined') return Promise.resolve();
    if (this.authSubPromise) return this.authSubPromise;
    api.setTokenGetter(getIdTokenOrNull);
    this.authSubPromise = subscribeAuth((snap) => {
      const wasSignedIn = Boolean(this.auth.uid);
      this.auth = snap;
      if (snap.uid) {
        writeAuthHint(true);
        if (!wasSignedIn) {
          void this.refreshPairStatus();
        }
      } else {
        if (wasSignedIn || snap.configured) {
          writeAuthHint(false);
        }
        this.pairStatus = null;
      }
    }).then(() => undefined);
    return this.authSubPromise;
  }

  init(): void {
    if (typeof window === 'undefined') return;

    this.locale = normalizeLocale(localStorage.getItem(LOCALE_KEY) || navigator.language);
    const savedTheme = localStorage.getItem(THEME_PREF_KEY) as ThemePreference | null;
    if (
      savedTheme === 'system' ||
      savedTheme === 'daylight' ||
      savedTheme === 'helium' ||
      savedTheme === 'volt' ||
      savedTheme === 'cyber' ||
      savedTheme === 'dark' ||
      savedTheme === 'light'
    ) {
      this.setThemePref(savedTheme);
    } else {
      this.setThemePref('system');
    }
    this.setSelectedTheme(this.selectedThemeId);
    this.loadOfflineDecks();

    const route = resolveInitialRoute(window.location);
    this.view = route.view;
    this.activeScenario = route.scenario;
    if (route.openSettings) {
      this.settingsOpen = true;
    }

    api.setTokenGetter(getIdTokenOrNull);
    if (this.settingsOpen || this.view !== 'stage' || readAuthHint()) {
      void this.ensureAuthSubscribed();
    }

    void this.bootstrapStage({
      geocacheId: route.geocacheId,
      scenario: route.scenario,
    });
  }

  setLocale(next: LocaleCode): void {
    this.locale = next;
    try {
      localStorage.setItem(LOCALE_KEY, next);
    } catch {
      // ignore storage errors
    }
  }

  setThemePref(next: ThemePreference): void {
    const normalized: ThemePreference =
      next === 'dark' ? 'helium' : next === 'light' ? 'daylight' : next;
    this.themePref = normalized;
    if (typeof document !== 'undefined') {
      if (normalized === 'system') {
        document.documentElement.removeAttribute('data-theme');
      } else {
        document.documentElement.setAttribute('data-theme', normalized);
      }
    }
    try {
      localStorage.setItem(THEME_PREF_KEY, normalized);
    } catch {
      // ignore
    }
  }

  activePaletteLabel(): StudioPalette {
    if (
      this.themePref === 'daylight' ||
      this.themePref === 'helium' ||
      this.themePref === 'volt' ||
      this.themePref === 'cyber'
    ) {
      return this.themePref;
    }
    if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: light)').matches) {
      return 'daylight';
    }
    return 'helium';
  }

  cyclePalette(): void {
    const current = this.activePaletteLabel();
    const idx = PALETTE_CYCLE.indexOf(current);
    const next = PALETTE_CYCLE[(idx + 1) % PALETTE_CYCLE.length];
    this.setThemePref(next);
  }

  setSelectedTheme(themeId: string): void {
    this.selectedThemeId = themeId;
    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute('data-weather-theme', themeId);
    }
  }

  async toggleSkyAudio(): Promise<void> {
    const next = !this.skyAudioEnabled;
    const active = await skySynth.setEnabled(next, this.skySliders);
    this.skyAudioEnabled = active;
  }

  navigate(next: ActiveView): void {
    this.view = next;
    if (next !== 'stage') {
      void this.ensureAuthSubscribed();
    }
    if (typeof window !== 'undefined') {
      const url = new URL(window.location.href);
      if (next === 'ops') {
        url.pathname = '/ops';
        url.search = '';
      } else {
        url.pathname = '/';
        url.searchParams.set('view', next);
      }
      window.history.replaceState({}, '', url.toString());
    }
  }

  async bootstrapStage(opts: {
    geocacheId?: string | null;
    themeId?: string | null;
    genreId?: string | null;
    scenario?: string | null;
  } = {}): Promise<void> {
    this.stageAbort?.abort();
    const ac = new AbortController();
    this.stageAbort = ac;
    this.loadingStage = true;
    this.errorBanner = null;
    if (!opts.scenario && !this.sky) {
      try {
        const raw = localStorage.getItem(SKY_SWR_KEY);
        if (raw) {
          const parsed = JSON.parse(raw) as { savedAt?: number; geocacheId?: string | null; sky?: SkyPayload; geocache?: Geocache | null };
          const targetId = opts.geocacheId || null;
          if (
            parsed?.sky &&
            typeof parsed.savedAt === 'number' &&
            Date.now() - parsed.savedAt <= SKY_SWR_TTL_MS &&
            (!targetId || targetId === parsed.geocacheId)
          ) {
            this.sky = { ...parsed.sky, stale: true };
            if (parsed.geocache) this.geocache = parsed.geocache;
            if (parsed.sky.vector) {
              this.skySliders = { ...parsed.sky.vector };
            }
          }
        }
      } catch {
        // ignore storage errors
      }
    }
    try {
      const data = await api.stageInit(
        {
          geocacheId: opts.geocacheId,
          themeId: opts.themeId,
          genreId: opts.genreId || this.selectedGenreId,
          scenario: opts.scenario,
          length: 12,
        },
        ac.signal
      );
      if (this.stageAbort !== ac) return;
      this.sky = data.sky;
      this.forecast = data.forecast;
      this.geocache = data.geocache;
      this.geocaches = data.geocaches;
      this.themes = data.themes;
      this.genres = data.genres;
      this.suggestedThemeId = data.suggested_theme_id;
      this.setSelectedTheme(data.playlist?.theme_id || data.suggested_theme_id);
      this.selectedGenreId = data.playlist?.genre_id || 'any';
      this.isSimulated = Boolean(opts.scenario);
      this.simResult = null;
      this.skySliders = { ...data.sky.vector };
      this.lastBucket = barometerDetentBucket(trendNormToHpa(this.skySliders.pressure_trend_6h ?? 0));
      this.playlist = data.playlist;
      previewPlayer.setPlaylist(data.playlist?.tracks || []);
      skySynth.updateSky(this.skySliders);
      if (!opts.scenario) {
        try {
          localStorage.setItem(
            SKY_SWR_KEY,
            JSON.stringify({
              savedAt: Date.now(),
              geocacheId: data.geocache?.id ?? null,
              sky: data.sky,
              geocache: data.geocache,
            })
          );
        } catch {
          // ignore storage errors
        }
      }
    } catch (err) {
      if ((err as { name?: string })?.name === 'AbortError') return;
      this.errorBanner = err instanceof Error ? err.message : 'Unable to reach stage service';
    } finally {
      if (this.stageAbort === ac) {
        this.loadingStage = false;
      }
    }
  }

  async teleportRandom(): Promise<void> {
    if (this.geocaches.length === 0) {
      await this.bootstrapStage({ geocacheId: 'random' });
      return;
    }
    const pool = this.geocaches.filter((g) => g.id !== this.geocache?.id);
    const pick = pool[Math.floor(Math.random() * pool.length)] || this.geocaches[0];
    await this.selectGeocache(pick.id);
  }

  async selectGeocache(id: string): Promise<void> {
    this.activeScenario = null;
    await this.bootstrapStage({
      geocacheId: id,
      themeId: null,
      genreId: this.selectedGenreId,
    });
  }

  updatePressureTrend(normValue: number): void {
    const clamped = Math.max(-1, Math.min(1, normValue));
    const hpa = trendNormToHpa(clamped);
    const bucket = barometerDetentBucket(hpa);
    if (bucket !== this.lastBucket) {
      this.lastBucket = bucket;
      skySynth.playDetentClick(bucket);
      if (this.hapticsEnabled && typeof navigator !== 'undefined' && 'vibrate' in navigator) {
        try {
          navigator.vibrate(8);
        } catch {
          // ignore
        }
      }
    }
    this.isSimulated = true;
    this.activeScenario = null;
    this.skySliders = { ...this.skySliders, pressure_trend_6h: clamped };
    skySynth.updateSky(this.skySliders);
    this.scheduleSimulate();
  }

  async resetToLiveSky(): Promise<void> {
    this.isSimulated = false;
    this.activeScenario = null;
    this.simResult = null;
    await this.bootstrapStage({
      geocacheId: this.geocache?.id ?? null,
      themeId: null,
      genreId: this.selectedGenreId,
      scenario: null,
    });
  }

  async applyScenario(scenario: string): Promise<void> {
    this.activeScenario = scenario;
    this.isSimulated = true;
    if (this.simTimer) {
      clearTimeout(this.simTimer);
      this.simTimer = null;
    }
    this.simAbort?.abort();
    const ac = new AbortController();
    this.simAbort = ac;
    this.simulating = true;
    try {
      const sim = await api.simulateSky(
        {
          scenario,
          theme_id: this.selectedThemeId,
          genre_id: this.selectedGenreId,
          length: 12,
        },
        ac.signal
      );
      if (this.simAbort !== ac) return;
      this.simResult = sim;
      this.skySliders = { ...sim.sky };
      this.lastBucket = barometerDetentBucket(trendNormToHpa(sim.sky.pressure_trend_6h ?? 0));
      skySynth.updateSky(this.skySliders);
    } catch (err) {
      if ((err as { name?: string })?.name === 'AbortError') return;
      this.errorBanner = err instanceof Error ? err.message : 'Simulation failed';
    } finally {
      if (this.simAbort === ac) {
        this.simulating = false;
      }
    }
  }

  private scheduleSimulate(): void {
    if (this.simTimer) clearTimeout(this.simTimer);
    this.simTimer = setTimeout(() => {
      this.simTimer = null;
      void this.runSimulateNow();
    }, SIMULATE_DEBOUNCE_MS);
  }

  async runSimulateNow(): Promise<void> {
    this.simAbort?.abort();
    const ac = new AbortController();
    this.simAbort = ac;
    this.simulating = true;
    try {
      const sim = await api.simulateSky(
        {
          sky: this.skySliders,
          theme_id: this.selectedThemeId,
          genre_id: this.selectedGenreId,
          length: 12,
        },
        ac.signal
      );
      if (this.simAbort !== ac) return;
      this.simResult = sim;
    } catch (err) {
      if ((err as { name?: string })?.name === 'AbortError') return;
      // keep existing readings on transient simulation hiccup
    } finally {
      if (this.simAbort === ac) {
        this.simulating = false;
      }
    }
  }

  async forgeCurrent(): Promise<void> {
    this.forging = true;
    this.errorBanner = null;
    try {
      const coords = this.geocache
        ? { latitude: this.geocache.lat, longitude: this.geocache.lon, label: this.geocache.label }
        : { latitude: 50.8503, longitude: 4.3517, label: 'Brussels' };
      const customTrend = Math.max(
        -12,
        Math.min(12, trendNormToHpa(this.skySliders.pressure_trend_6h ?? 0))
      );
      const payload: Record<string, unknown> = {
        coordinates: coords,
        geocache_id: this.geocache?.id ?? null,
        theme_id: this.selectedThemeId,
        genre_id: this.selectedGenreId,
        length: 14,
        sink: this.auth.uid ? 'auto' : 'm3u',
        custom_trend_hpa: customTrend,
      };
      if (this.durationMin !== null) payload.duration_min = this.durationMin;
      if (this.frontEtaMin !== null) payload.front_eta_min = this.frontEtaMin;

      const res = await api.forge(payload);
      this.playlist = res.playlist;
      previewPlayer.setPlaylist(res.playlist.tracks || []);
    } catch (err) {
      this.errorBanner = err instanceof Error ? err.message : 'Forge failed';
    } finally {
      this.forging = false;
    }
  }

  async voteTrack(trackKey: string, signal: 'loved' | 'skipped'): Promise<void> {
    this.feedbackMap = { ...this.feedbackMap, [trackKey]: signal };
    if (!this.playlist || !this.auth.uid) {
      this.lastVoteNotice = 'Vote noted locally — sign in under SETUP to train your 9×7 Almanac.';
      return;
    }
    try {
      const res = await api.recordFeedback(this.playlist.id, trackKey, signal);
      this.lastVoteNotice = res.recorded
        ? `${signal === 'loved' ? '♥ Loved' : '✕ Skipped'} saved to Almanac — training your 9×7 matrix.`
        : 'Vote kept locally (Almanac temporarily unavailable).';
    } catch {
      this.lastVoteNotice = 'Vote kept locally (network hiccup).';
    }
  }

  async refreshPairStatus(): Promise<void> {
    try {
      this.pairStatus = await api.pairStatus();
    } catch {
      // ignore
    }
  }

  private loadOfflineDecks(): void {
    try {
      const raw = localStorage.getItem(OFFLINE_DECKS_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) this.offlineDecks = parsed;
      }
    } catch {
      this.offlineDecks = [];
    }
  }

  saveCurrentOffline(): void {
    if (!this.playlist) return;
    const item: SavedOfflineDeck = {
      id: this.playlist.id,
      title: this.playlist.title,
      theme_id: this.playlist.theme_id,
      genre_id: this.playlist.genre_id,
      saved_at: new Date().toISOString(),
      tracks: this.playlist.tracks.map((st) => ({
        title: st.track.title,
        artist: st.track.artist,
        why: st.why,
      })),
    };
    const next = [item, ...this.offlineDecks.filter((d) => d.id !== item.id)].slice(0, 12);
    this.offlineDecks = next;
    try {
      localStorage.setItem(OFFLINE_DECKS_KEY, JSON.stringify(next));
    } catch {
      // ignore quota errors
    }
  }

  isCurrentSavedOffline(): boolean {
    if (!this.playlist) return false;
    return this.offlineDecks.some((d) => d.id === this.playlist?.id);
  }
}

export const bgStore = new BarogrooveStore();
