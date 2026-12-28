import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/svelte';
import { api, type ScoredTrack, type SimulateResponse, type StageInitResponse } from '../lib/api';
import { previewPlayer } from '../lib/audio/player';
import * as firebaseAuth from '../lib/firebaseAuth';
import { AUTH_HINT_KEY, bgStore } from '../lib/stores.svelte';
import SkyCanvas from '../components/stage/SkyCanvas.svelte';

function makeTrack(title = 'Subzero', artist = 'Biosphere'): ScoredTrack {
  return {
    track: {
      key: `${artist.toLowerCase()}::${title.toLowerCase()}`,
      title,
      artist,
    },
    score: 0.9,
    why: 'Matches falling pressure.',
  };
}

function makeStagePayload(): StageInitResponse {
  return {
    sky: {
      dims: ['pressure_trend_6h'],
      vector: {
        pressure_trend_6h: -0.4,
        pressure_norm_deviation: 0,
        temp_norm_deviation: 0,
        sun_elevation: 0.2,
        golden_hour_proximity: 0,
        gust_variance: 0.2,
        cloud_depth: 0.5,
        precip_intensity: 0,
        daylight_delta: 0,
      },
      summary: 'Barometer falling.',
      notes: [],
      observed_at: '2026-12-28T11:00:00Z',
      coordinates: { latitude: 50.8503, longitude: 4.3517, label: 'Brussels' },
      geocache: null,
      stale: false,
      source: 'open-meteo',
      degraded: false,
      degradations: [],
    },
    forecast: {
      classification: 'falling',
      horizon_hours: 6,
      pressure_slope_3h: -1.5,
      pressure_slope_6h: -3.0,
      note: 'Falling.',
      trajectory: [],
      sonic_shift: { bpm_current: 112, bpm_in_6h: 118, bpm_delta: 6, delta: {} },
    },
    geocache: null,
    geocaches: [],
    themes: [],
    genres: [],
    suggested_theme_id: 'petrichor',
    playlist: {
      id: 'pl-1',
      title: 'Test Set',
      subtitle: 'Petrichor',
      tracks: [makeTrack()],
      sky: {},
      sonic_target: { tempo_bpm: 112 },
      theme_id: 'petrichor',
      genre_id: 'any',
      rationale: {
        headline: 'Test',
        body: 'Test body',
        sky_reading: [],
        sonic_moves: [],
        confidence: 0.9,
        degraded: [],
      },
      sink: { kind: 'm3u', ok: true, payload: '#EXTM3U' },
    },
    rationale: {
      headline: 'Test',
      body: 'Test body',
      sky_reading: [],
      sonic_moves: [],
      confidence: 0.9,
      degraded: [],
    },
    degraded: [],
    signed_in: false,
    cached: true,
    latency_ms: 2,
  };
}

function makeSimPayload(bpm = 116): SimulateResponse {
  return {
    sky: { pressure_trend_6h: -0.5 },
    sky_summary: 'Simulated sky.',
    sonic: { tempo: 0.5 },
    bpm,
    arc: { id: 'arch', name: 'Arch', description: '', reason: '', peak_at: 0.5, curve: [0.5] },
    attributions: [],
    theme: { id: 'petrichor', name: 'Petrichor', tagline: '', voice: '' },
    suggested_theme: { id: 'petrichor', name: 'Petrichor', tagline: '', confidence: 0.8 },
    corridor: { id: 'any', name: 'Any', width: 1 },
    rationale: {
      headline: 'Simulated',
      short_headline: 'Sim',
      body: 'Simulated',
      sky_reading: [],
      sonic_moves: [],
      confidence: 0.9,
    },
    elapsed_ms: 1.2,
  };
}

function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.has(key) ? store.get(key)! : null;
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, String(value));
    },
  };
}

describe('BAROGROOVE frontend performance & resilience', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', createMemoryStorage());
    bgStore.view = 'stage';
    bgStore.settingsOpen = false;
    bgStore.errorBanner = null;
    bgStore.auth = {
      uid: null,
      email: null,
      displayName: null,
      photoURL: null,
      configured: false,
    };
    window.history.replaceState({}, '', '/');
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('defers subscribeAuth on anonymous Stage init and activates lazily on navigate/ensureAuthSubscribed', async () => {
    const subSpy = vi.spyOn(firebaseAuth, 'subscribeAuth').mockResolvedValue(() => {});
    vi.spyOn(api, 'stageInit').mockResolvedValue(makeStagePayload());

    const { bgStore: freshStore } = await (async () => {
      vi.resetModules();
      return await import('../lib/stores.svelte');
    })();

    const freshSubSpy = vi
      .spyOn(await import('../lib/firebaseAuth'), 'subscribeAuth')
      .mockImplementation(async (cb) => {
        cb({
          uid: 'uid-lazy',
          email: 'lazy@example.com',
          displayName: 'Lazy User',
          photoURL: null,
          configured: true,
        });
        return () => {};
      });
    const freshApi = (await import('../lib/api')).api;
    vi.spyOn(freshApi, 'stageInit').mockResolvedValue(makeStagePayload());
    vi.spyOn(freshApi, 'pairStatus').mockResolvedValue({
      user_id: 'uid-lazy',
      signed_in: true,
      spotify: { connected: false, paired: false, account: null },
      lastfm: { connected: false, paired: false, account: null },
    });

    freshStore.init();
    expect(freshSubSpy).not.toHaveBeenCalled();
    expect(localStorage.getItem(AUTH_HINT_KEY)).toBeNull();

    // Navigating off Stage triggers lazy auth subscription and records auth hint on sign-in
    freshStore.navigate('almanac');
    await Promise.resolve();
    await Promise.resolve();
    expect(freshSubSpy).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem(AUTH_HINT_KEY)).toBe('1');

    // Repeat calls stay idempotent
    await freshStore.ensureAuthSubscribed();
    expect(freshSubSpy).toHaveBeenCalledTimes(1);
    subSpy.mockRestore();
  });

  it('debounces barometer simulation at 140ms and aborts superseded in-flight simulateSky calls', async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    let callCount = 0;

    vi.spyOn(api, 'simulateSky').mockImplementation((_body, signal) => {
      callCount += 1;
      if (signal) signals.push(signal);
      if (callCount === 1) {
        return new Promise((_resolve, reject) => {
          signal?.addEventListener('abort', () => {
            reject(Object.assign(new Error('Aborted'), { name: 'AbortError' }));
          });
        });
      }
      return Promise.resolve(makeSimPayload(128));
    });

    // Rapid scrub movements coalesce into a single request at 140ms
    bgStore.updatePressureTrend(-0.2);
    bgStore.updatePressureTrend(-0.4);
    bgStore.updatePressureTrend(-0.6);
    expect(callCount).toBe(0);

    await vi.advanceTimersByTimeAsync(139);
    expect(callCount).toBe(0);

    await vi.advanceTimersByTimeAsync(2);
    expect(callCount).toBe(1);
    expect(signals[0]?.aborted).toBe(false);

    // Next simulation aborts the in-flight request cleanly without raising errorBanner
    await bgStore.runSimulateNow();
    expect(callCount).toBe(2);
    expect(signals[0]?.aborted).toBe(true);
    expect(signals[1]?.aborted).toBe(false);
    expect(bgStore.simResult?.bpm).toBe(128);
    expect(bgStore.errorBanner).toBeNull();
  });

  it('defers /api/audio/preview on setPlaylist() and sanitizes unsafe preview/artwork/embed URLs', async () => {
    const previewSpy = vi.spyOn(api, 'audioPreview').mockResolvedValue({
      ok: true,
      artist: 'Biosphere',
      title: 'Subzero',
      source: 'itunes',
      preview_url: 'javascript:alert(1)',
      artwork_url: 'http://insecure.example.com/art.jpg',
      track_view_url: null,
      duration_ms: 30000,
      spotify_uri: null,
      spotify_embed_url: 'https://evil.example.com/embed/track/123',
      cached: false,
    });

    previewPlayer.setPlaylist([makeTrack()]);
    expect(previewSpy).not.toHaveBeenCalled();

    const snapBox: {
      current: {
        previewUrl: string | null;
        artworkUrl: string | null;
        spotifyEmbedUrl: string | null;
        previewSource: string;
      } | null;
    } = { current: null };
    const unsub = previewPlayer.subscribe((s) => {
      snapBox.current = s;
    });

    await previewPlayer.selectTrack(0, false);
    expect(previewSpy).toHaveBeenCalledTimes(1);
    expect(snapBox.current?.previewUrl).toBeNull();
    expect(snapBox.current?.artworkUrl).toBeNull();
    expect(snapBox.current?.spotifyEmbedUrl).toBeNull();
    expect(snapBox.current?.previewSource).toBe('none');
    unsub();
  });

  it('caches SkyCanvas radial aura offscreen and responds to live prefers-reduced-motion changes', () => {
    const motionHolder: { listener: ((ev: MediaQueryListEvent) => void) | null } = {
      listener: null,
    };
    let reduceMatches = false;
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query.includes('prefers-reduced-motion') ? reduceMatches : false,
      media: query,
      onchange: null,
      addEventListener: (_type: string, fn: EventListenerOrEventListenerObject) => {
        if (typeof fn === 'function') {
          motionHolder.listener = fn as (ev: MediaQueryListEvent) => void;
        }
      },
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    const gradientSpy = vi.fn(() => ({ addColorStop: vi.fn() }));
    const drawImageSpy = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(
      () =>
        ({
          setTransform: vi.fn(),
          clearRect: vi.fn(),
          createRadialGradient: gradientSpy,
          fillRect: vi.fn(),
          drawImage: drawImageSpy,
          beginPath: vi.fn(),
          moveTo: vi.fn(),
          lineTo: vi.fn(),
          stroke: vi.fn(),
          fillStyle: '',
          strokeStyle: '',
          lineWidth: 1,
        }) as unknown as CanvasRenderingContext2D
    );

    const rafCallbacks: FrameRequestCallback[] = [];
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    const cancelSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});

    render(SkyCanvas, {
      props: {
        sky: { pressure_trend_6h: -0.3, sun_elevation: 0.2, golden_hour_proximity: 0.1 },
        themeId: 'petrichor',
        palette: 'helium',
      },
    });

    // Initial frame builds the 2 aura gradients once into offscreen cache and composites via drawImage
    expect(gradientSpy).toHaveBeenCalledTimes(2);
    expect(drawImageSpy).toHaveBeenCalledTimes(1);
    expect(rafSpy).toHaveBeenCalledTimes(1);

    // Subsequent RAF frame reuses cached aura without allocating new gradients
    rafCallbacks.shift()?.(16);
    expect(gradientSpy).toHaveBeenCalledTimes(2);
    expect(drawImageSpy).toHaveBeenCalledTimes(2);

    // Toggling prefers-reduced-motion to true cancels RAF loop
    reduceMatches = true;
    motionHolder.listener?.({ matches: true } as MediaQueryListEvent);
    expect(cancelSpy).toHaveBeenCalled();
    const callsAfterReduce = rafSpy.mock.calls.length;
    expect(rafCallbacks.length).toBeGreaterThanOrEqual(0);

    // Toggling prefers-reduced-motion back to false resumes RAF loop
    reduceMatches = false;
    motionHolder.listener?.({ matches: false } as MediaQueryListEvent);
    expect(rafSpy.mock.calls.length).toBeGreaterThan(callsAfterReduce);
  });
});
