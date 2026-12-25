import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import App from '../App.svelte';
import A2uiCardRenderer from '../components/a2ui/A2uiCardRenderer.svelte';
import SetlistDeck from '../components/stage/SetlistDeck.svelte';
import { api, type Playlist } from '../lib/api';
import { bgStore } from '../lib/stores.svelte';
import AlmanacView from '../views/AlmanacView.svelte';

function makePlaylist(id = 'forge-synth-1'): Playlist {
  return {
    id,
    title: 'Brussels Falling Barometer',
    subtitle: 'Petrichor × Krautrock',
    theme_id: 'petrichor',
    genre_id: 'krautrock',
    sky: { pressure_trend_6h: -0.75 },
    sonic_target: { tempo: 0.45 },
    rationale: {
      headline: 'Pressure falling fast.',
      body: 'Steady motorik propulsion.',
      sky_reading: ['-7.5 hPa / 6h'],
      sonic_moves: ['tempo +0.08'],
      confidence: 0.85,
      degraded: [],
    },
    sink: { kind: 'm3u', ok: true, payload: '#EXTM3U\n#EXTINF:-1,Artist A - Track A' },
    tracks: [
      {
        track: { key: 'artist-a::track-a', title: 'Track A', artist: 'Artist A' },
        score: 0.92,
        why: 'Fits falling pressure.',
      },
    ],
  };
}

describe('BAROGROOVE v2 Svelte-to-FastAPI contract drift regressions', () => {
  beforeEach(() => {
    bgStore.auth = {
      uid: 'user-123',
      email: 'alice@example.com',
      displayName: 'Alice',
      photoURL: null,
      configured: true,
    };
    bgStore.playlist = makePlaylist();
    bgStore.feedbackMap = {};
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('AlmanacView consumes backend nudge-diff (sample_count, delta_matrix, divergences) and history (track_count)', async () => {
    const zeroRow = [0, 0, 0, 0, 0, 0, 0];
    const deltaMatrix = Array.from({ length: 9 }, (_, r) =>
      r === 0 ? [0.045, 0, 0, 0, 0, 0, 0] : [...zeroRow]
    );

    vi.spyOn(api, 'datavizDashboard').mockResolvedValue({
      summary_stats: {
        total_scrobbles_analyzed: 420,
        avg_bpm: 112.4,
        dominant_weather_theme: 'Petrichor',
        dominant_genre: 'Krautrock',
        pressure_sensitivity_index: 0.312,
      },
      pressure_vs_bpm: [],
      weather_affinity_breakdown: [],
    });

    vi.spyOn(api, 'almanacNudgeDiff').mockResolvedValue({
      title: 'Your Sky vs. Base Physics',
      user_id: 'user-123',
      active: true,
      sample_count: 14,
      min_samples: 12,
      samples_until_active: 0,
      confidence: 0.42,
      delta_matrix: deltaMatrix,
      divergences: [
        {
          sky_dim: 'pressure_trend_6h',
          sonic_dim: 'valence',
          base_value: 0.1,
          delta: 0.045,
          effective_value: 0.145,
          direction: 'amplified',
          summary: 'Rising pressure trend leans valence higher than base physics.',
        },
      ],
    });

    vi.spyOn(api, 'almanacHistory').mockResolvedValue({
      count: 1,
      entries: [
        {
          id: 'forge-synth-1',
          title: 'Brussels Falling Barometer',
          track_count: 12,
        },
      ],
      items: [
        {
          id: 'forge-synth-1',
          title: 'Brussels Falling Barometer',
          track_count: 12,
        },
      ],
    });

    render(AlmanacView);

    await waitFor(() => {
      expect(screen.getByText(/14 samples · conf 0\.42/)).toBeTruthy();
    });
    expect(screen.getByText(/pressure_trend_6h → valence/)).toBeTruthy();
    expect(screen.getByText('+0.045')).toBeTruthy();
    expect(screen.getByText('12 tracks')).toBeTruthy();
  });

  it('AlmanacView handles cold-start nudge-diff with empty divergences without throwing', async () => {
    vi.spyOn(api, 'datavizDashboard').mockResolvedValue({
      summary_stats: {
        total_scrobbles_analyzed: null,
        avg_bpm: null,
        dominant_weather_theme: null,
        dominant_genre: null,
        pressure_sensitivity_index: null,
      },
      pressure_vs_bpm: [],
      weather_affinity_breakdown: [],
    });
    vi.spyOn(api, 'almanacNudgeDiff').mockResolvedValue({
      user_id: 'user-123',
      active: false,
      sample_count: 3,
      samples_until_active: 9,
      confidence: 0,
      delta_matrix: Array.from({ length: 9 }, () => [0, 0, 0, 0, 0, 0, 0]),
      divergences: [],
    });
    vi.spyOn(api, 'almanacHistory').mockResolvedValue({ count: 0, entries: [], items: [] });

    render(AlmanacView);

    await waitFor(() => {
      expect(screen.getByText(/3 samples · conf 0\.00/)).toBeTruthy();
    });
    expect(screen.getByText(/9 more love\/skip votes needed/)).toBeTruthy();
  });

  it('SetlistDeck love/skip votes emit backend-accepted "loved" and "skipped" signals', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ recorded: true, detail: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );

    render(SetlistDeck);

    const loveBtn = screen.getByTitle('Love track');
    await fireEvent.click(loveBtn);
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledTimes(1);
    });
    const loveReq = fetchSpy.mock.calls[0];
    expect(loveReq[0]).toBe('/api/almanac/feedback');
    expect(JSON.parse(String((loveReq[1] as RequestInit).body))).toEqual({
      playlist_id: 'forge-synth-1',
      track_key: 'artist-a::track-a',
      signal: 'loved',
    });

    const skipBtn = screen.getByTitle('Skip track');
    await fireEvent.click(skipBtn);
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledTimes(2);
    });
    const skipReq = fetchSpy.mock.calls[1];
    expect(JSON.parse(String((skipReq[1] as RequestInit).body))).toEqual({
      playlist_id: 'forge-synth-1',
      track_key: 'artist-a::track-a',
      signal: 'skipped',
    });
  });

  it('A2uiCardRenderer renders /api/surfaces/telemetry Column + contents + TelemetryInspector entries', () => {
    const envelopes = [
      { createSurface: { surfaceId: 'telemetry' } },
      {
        updateComponents: {
          surfaceId: 'telemetry',
          components: [
            {
              id: 'root',
              component: 'Column',
              children: ['telemetryInspector'],
              direction: 'vertical',
              properties: {},
            },
            {
              id: 'telemetryInspector',
              component: 'TelemetryInspector',
              title: { path: '/telemetry/title' },
              subtitle: { path: '/telemetry/subtitle' },
              totalAiCalls: { path: '/telemetry/totalAiCalls' },
              totalTokens: { path: '/telemetry/totalTokens' },
              avgLatencyMs: { path: '/telemetry/avgLatencyMs' },
              entries: { componentId: 'telemetryEntry', dataBinding: '/telemetry/entries' },
              items: { path: '/telemetry/entries' },
              properties: {
                title: { path: '/telemetry/title' },
                subtitle: { path: '/telemetry/subtitle' },
                entries: { path: '/telemetry/entries' },
              },
            },
          ],
        },
      },
      {
        updateDataModel: {
          surfaceId: 'telemetry',
          path: '/',
          contents: {
            telemetry: {
              surfaceId: 'telemetry',
              title: 'AI Observability & Telemetry Inspector',
              subtitle: 'Live Vertex AI Gemini Helium & Neon Trace Stream',
              totalAiCalls: 2,
              totalTokens: 1939,
              activeSessions: 1,
              storedMemories: 4,
              avgLatencyMs: 142.5,
              entries: [
                {
                  trajectoryId: 'traj-1',
                  surface: 'advisor',
                  endpoint: 'POST /api/advisor/live',
                  executionPath: 'gemini-helium',
                  latencyMs: 142.5,
                  totalTokens: 1900,
                  traceId: 'trace-1',
                  createdAt: '2026-03-14T17:06:00Z',
                  status: 'ok',
                },
              ],
            },
          },
        },
      },
    ];

    render(A2uiCardRenderer, { props: { envelopes } });
    expect(screen.queryByText('[Column]')).toBeNull();
    expect(screen.getByText('AI Observability & Telemetry Inspector')).toBeTruthy();
    expect(screen.getByText('1 recent traces')).toBeTruthy();
    expect(screen.getByText('POST /api/advisor/live')).toBeTruthy();
    expect(screen.getByText('gemini-helium')).toBeTruthy();
    expect(screen.getByText('142.5ms')).toBeTruthy();
  });

  it('SetlistDeck Copy Share Link publishes the forge before copying /share/<id>', async () => {
    vi.spyOn(api, 'postcardSvg').mockResolvedValue('<svg></svg>');
    const publishSpy = vi.spyOn(api, 'publishForge').mockResolvedValue({
      ok: true,
      playlist_id: 'forge-synth-1',
      public: true,
      share_path: '/share/forge-synth-1',
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });

    render(SetlistDeck);
    await fireEvent.click(screen.getByRole('button', { name: 'Postcard' }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Copy Share Link' })).toBeTruthy();
    });

    await fireEvent.click(screen.getByRole('button', { name: 'Copy Share Link' }));
    await waitFor(() => {
      expect(publishSpy).toHaveBeenCalledWith('forge-synth-1');
      expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/share/forge-synth-1`);
      expect(screen.getByText('Copied share link!')).toBeTruthy();
    });
  });

  it('SetlistDeck Copy Share Link does not copy link when publish fails', async () => {
    vi.spyOn(api, 'postcardSvg').mockResolvedValue('<svg></svg>');
    vi.spyOn(api, 'publishForge').mockRejectedValue(new Error('Authentication required'));
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });

    render(SetlistDeck);
    await fireEvent.click(screen.getByRole('button', { name: 'Postcard' }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Copy Share Link' })).toBeTruthy();
    });

    await fireEvent.click(screen.getByRole('button', { name: 'Copy Share Link' }));
    await waitFor(() => {
      expect(screen.getByText('Authentication required')).toBeTruthy();
    });
    expect(writeText).not.toHaveBeenCalled();
  });

  it('App renders lean 4-item OSS footer (GitHub, Made with ❤️ by web3.netdev.be, Privacy dialog, Cookies)', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    vi.spyOn(bgStore, 'init').mockImplementation(() => {});
    const { container } = render(App);

    const skipLink = container.querySelector('a.skip-link[href="#main-content"]');
    expect(skipLink).toBeTruthy();

    const footer = container.querySelector('footer');
    expect(footer).toBeTruthy();
    expect(footer?.textContent).not.toContain('Agentic Platform Team');
    expect(footer?.textContent).not.toContain('© 2026 BAROGROOVE');

    const links = Array.from(footer?.querySelectorAll('a') ?? []);
    expect(links.map((a) => a.getAttribute('href'))).toEqual([
      'https://github.com/jpaquay/barogroove',
      'https://web3.netdev.be/',
    ]);
    expect(links[0]?.textContent?.trim()).toBe('GitHub');
    expect(links[1]?.textContent?.trim()).toBe('web3.netdev.be');
    expect(footer?.textContent).toContain('Made with ❤️ by web3.netdev.be');

    const buttons = Array.from(footer?.querySelectorAll('button') ?? []);
    expect(buttons.map((b) => b.textContent?.trim())).toEqual(['Privacy', 'Cookies']);
    expect(buttons[1]?.hasAttribute('data-nd-consent')).toBe(true);

    // Privacy button opens accessible native <dialog> disclosing Firebase Auth, Spotify/Last.fm OAuth, and GA4
    await fireEvent.click(buttons[0]!);
    const dialog = container.querySelector('dialog.privacy-dialog');
    expect(dialog).toBeTruthy();
    expect(dialog?.textContent).toContain('Firebase Auth');
    expect(dialog?.textContent).toContain('Spotify');
    expect(dialog?.textContent).toContain('Last.fm');
    expect(dialog?.textContent).toContain('GA4');
  });

  it('AlmanacView displays Loved Tracks KPI, freshness timestamp, and surfaces Refresh & Sync warnings', async () => {
    bgStore.pairStatus = {
      user_id: 'user-123',
      signed_in: true,
      spotify: { connected: false, paired: false, account: null },
      lastfm: { connected: true, paired: true, account: 'alice_lfm' },
    };
    const dashMock = vi.spyOn(api, 'datavizDashboard').mockResolvedValue({
      summary_stats: {
        total_scrobbles_analyzed: 164598,
        avg_bpm: 104.6,
        dominant_weather_theme: 'petrichor',
        dominant_genre: 'atmospheric',
        pressure_sensitivity_index: 0.21,
        loved_tracks_count: 39,
        loved_scrobbles_count: 1531,
        last_scrobble_at: '2026-11-30T10:57:56Z',
        last_synced_at: '2026-12-23T12:00:00Z',
        lastfm_username: 'alice_lfm',
        is_seed_corpus: false,
      },
      pressure_vs_bpm: [],
      weather_affinity_breakdown: [
        {
          theme_id: 'petrichor',
          theme_name: 'Petrichor',
          scrobble_count: 31822,
          percentage: 19.8,
          avg_bpm: 104,
          top_artist: 'Serge Gainsbourg',
        },
      ],
    });
    vi.spyOn(api, 'almanacNudgeDiff').mockResolvedValue({
      user_id: 'user-123',
      active: false,
      sample_count: 0,
      samples_until_active: 12,
      confidence: 0,
      delta_matrix: Array.from({ length: 9 }, () => [0, 0, 0, 0, 0, 0, 0]),
      divergences: [],
    });
    vi.spyOn(api, 'almanacHistory').mockResolvedValue({ count: 0, entries: [], items: [] });
    const syncSpy = vi.spyOn(api, 'syncScrobbles').mockResolvedValue({
      count: 50,
      is_seed_corpus: false,
      cache_status: 'WAREHOUSE_REFRESH_LASTFM_PRO_REQUIRED',
      delta_added: 0,
      loved_tracks_count: 39,
      sync_warning: 'Last.fm API returned Error 33 (Pro Required) for read endpoints.',
    });

    render(AlmanacView);

    await waitFor(() => {
      expect(screen.getByText('164,598')).toBeTruthy();
      expect(screen.getByText('1,531 loved plays')).toBeTruthy();
      expect(screen.getByText('@alice_lfm')).toBeTruthy();
    });

    const refreshBtn = screen.getByRole('button', { name: /Refresh & Sync/i });
    await fireEvent.click(refreshBtn);

    await waitFor(() => {
      expect(syncSpy).toHaveBeenCalledWith('alice_lfm');
      expect(dashMock).toHaveBeenCalledTimes(2);
      expect(
        screen.getByText('Last.fm API returned Error 33 (Pro Required) for read endpoints.')
      ).toBeTruthy();
    });
  });

  it('App Palette button cycles Daylight -> Helium -> Volt -> Cyber on document root', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    vi.spyOn(bgStore, 'init').mockImplementation(() => {});
    bgStore.setThemePref('daylight');

    render(App);
    const paletteBtn = screen.getByRole('button', { name: /Cycle studio palette/i });
    expect(document.documentElement.getAttribute('data-theme')).toBe('daylight');

    await fireEvent.click(paletteBtn);
    expect(document.documentElement.getAttribute('data-theme')).toBe('helium');

    await fireEvent.click(paletteBtn);
    expect(document.documentElement.getAttribute('data-theme')).toBe('volt');

    await fireEvent.click(paletteBtn);
    expect(document.documentElement.getAttribute('data-theme')).toBe('cyber');
  });

  it('SetlistDeck defaults to Spotify Embed when URI/URL exists and allows switching to 30s Sample', async () => {
    bgStore.playlist = {
      ...makePlaylist('forge-spotify-1'),
      sink: {
        kind: 'spotify',
        ok: true,
        external_url: 'https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M',
      },
    };
    const { container } = render(SetlistDeck);
    await waitFor(() => {
      const iframe = container.querySelector('iframe[title="Spotify Player"]');
      expect(iframe).toBeTruthy();
      expect(iframe?.getAttribute('src')).toContain('open.spotify.com/embed/playlist/37i9dQZF1DXcBWIGoYBM5M');
    });

    await fireEvent.click(screen.getByRole('button', { name: '30s Sample' }));
    await waitFor(() => {
      expect(container.querySelector('iframe[title="Spotify Player"]')).toBeNull();
      expect(screen.getByRole('button', { name: 'Play preview' })).toBeTruthy();
    });
  });

  it('DiscoverModal renders SoundHound / Google Hum companions and submits paste-to-forge', async () => {
    const DiscoverModal = (await import('../components/stage/DiscoverModal.svelte')).default;
    vi.spyOn(api, 'discoverCapabilities').mockResolvedValue({
      gemini_audio: true,
      soundhound_houndify: false,
      audd: false,
      google_hum_companion: true,
      notes: [],
    });
    const forged = makePlaylist('forge-disc-1');
    const idSpy = vi.spyOn(api, 'discoverIdentify').mockResolvedValue({
      recognized: true,
      artist: 'Boards of Canada',
      title: 'Roygbiv',
      confidence: 0.9,
      match_source: 'pasted_seed',
      estimated_bpm: 94,
      recommended_theme_id: 'golden_hour',
      recommended_genre_id: 'electronic-mist',
      mood_summary: 'Warm tape-saturated synths.',
      seed_tracks: ['Boards of Canada - Roygbiv'],
      engine_used: 'gemini-helium',
      latency_ms: 42,
      forge_result: { playlist: forged, degraded: [] },
    });

    render(DiscoverModal);
    await fireEvent.click(screen.getByRole('button', { name: /SoundHound & Google Hum/i }));

    await waitFor(() => {
      expect(screen.getByText(/Open Google Hum-to-Search/i)).toBeTruthy();
      expect(screen.getByText(/Open SoundHound/i)).toBeTruthy();
    });

    const input = screen.getByLabelText(/Paste discovered song/i) as HTMLInputElement;
    await fireEvent.input(input, { target: { value: 'Boards of Canada - Roygbiv' } });
    await fireEvent.click(screen.getByRole('button', { name: /Forge Setlist/i }));

    await waitFor(() => {
      expect(idSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          mode: 'paste',
          query_text: 'Boards of Canada - Roygbiv',
          auto_forge: true,
        })
      );
      expect(bgStore.playlist?.id).toBe('forge-disc-1');
    });
  });
});
