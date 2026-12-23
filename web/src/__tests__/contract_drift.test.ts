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

  it('App renders v3 Agentic Platform Team footer without copyright attribution', () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    vi.spyOn(bgStore, 'init').mockImplementation(() => {});
    const { container } = render(App);
    const footer = container.querySelector('footer');
    expect(footer).toBeTruthy();
    expect(footer?.textContent?.trim()).toBe(
      'Built with ❤️ by the Agentic Platform Team at ⚡web3.netdev.be⚡'
    );
    expect(footer?.querySelector('em')).toBeTruthy();
    expect(footer?.textContent).not.toContain('© 2026 BAROGROOVE');
    const link = footer?.querySelector('a');
    expect(link?.getAttribute('href')).toBe('https://web3.netdev.be/');
  });
});
