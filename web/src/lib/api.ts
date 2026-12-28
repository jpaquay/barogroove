import type { A2uiEnvelope } from './a2ui/types';

export interface Geocache {
  id: string;
  name: string;
  city: string;
  country: string;
  label: string;
  lat: number;
  lon: number;
  tz_offset_hours: number;
  local_time: string;
  day_period: string;
  artist_highlight: string;
  description: string;
  vibe_tags: string[];
}

export interface SkyPayload {
  dims: string[];
  vector: Record<string, number>;
  summary: string;
  notes: string[];
  observed_at: string | null;
  coordinates: { latitude: number; longitude: number; timezone?: string; label?: string | null } | null;
  geocache: Geocache | null;
  stale: boolean;
  source: string;
  degraded: boolean;
  degradations: string[];
}

export interface ForecastPoint {
  time: string;
  hours_ahead: number;
  pressure_hpa: number;
}

export interface ForecastPayload {
  classification: string;
  horizon_hours: number;
  pressure_slope_3h: number;
  pressure_slope_6h: number;
  note: string;
  trajectory: ForecastPoint[];
  sonic_shift: {
    bpm_current: number;
    bpm_in_6h: number;
    bpm_delta: number;
    delta: Record<string, number>;
  };
}

export interface ThemeItem {
  id: string;
  name: string;
  tagline: string;
  description?: string;
  voice?: string;
  seed_tags?: string[];
  accent?: string;
}

export interface GenreItem {
  id: string;
  name: string;
  tags?: string[];
  width?: number;
}

export interface TrackItem {
  id?: string | null;
  key: string;
  title: string;
  artist: string;
  album?: string | null;
  tags?: string[];
  duration_ms?: number | null;
  spotify_uri?: string | null;
  lastfm_url?: string | null;
}

export interface ScoredTrack {
  track: TrackItem;
  score: number;
  why: string;
  provenance?: string;
  theme_fit?: number;
  sky_fit?: number;
  taste_affinity?: number;
  arc_target?: number;
}

export interface Playlist {
  id: string;
  title: string;
  subtitle: string;
  tracks: ScoredTrack[];
  sky: Record<string, unknown>;
  sonic_target: Record<string, number>;
  theme_id: string;
  genre_id: string;
  rationale: {
    headline: string;
    body: string;
    sky_reading: string[];
    sonic_moves: string[];
    taste_note?: string | null;
    confidence: number;
    degraded: string[];
  };
  sink: {
    kind: string;
    ok: boolean;
    external_id?: string | null;
    external_url?: string | null;
    payload?: string | null;
    matched?: number;
    requested?: number;
    message?: string | null;
  };
  created_at?: string;
  user_id?: string;
  is_public?: boolean;
}

export interface StageInitResponse {
  sky: SkyPayload;
  forecast: ForecastPayload;
  geocache: Geocache | null;
  geocaches: Geocache[];
  themes: ThemeItem[];
  genres: GenreItem[];
  suggested_theme_id: string;
  playlist: Playlist;
  rationale: Playlist['rationale'];
  degraded: string[];
  signed_in: boolean;
  cached: boolean;
  latency_ms: number;
}

export interface SimulateResponse {
  sky: Record<string, number>;
  sky_summary: string;
  sonic: Record<string, number>;
  bpm: number;
  arc: {
    id: string;
    name: string;
    description: string;
    reason: string;
    peak_at: number;
    curve: number[];
  };
  attributions: Array<{
    sky_dim: string;
    sonic_dim: string;
    contribution: number;
    direction: 'up' | 'down';
    note: string;
  }>;
  theme: { id: string; name: string; tagline: string; voice: string };
  suggested_theme: { id: string; name: string; tagline: string; confidence: number };
  corridor: { id: string; name: string; width: number };
  rationale: {
    headline: string;
    short_headline: string;
    body: string;
    sky_reading: string[];
    sonic_moves: string[];
    confidence: number;
  };
  elapsed_ms: number;
}

export interface AudioPreviewResponse {
  ok: boolean;
  artist: string;
  title: string;
  source: 'itunes' | 'deezer' | 'none';
  preview_url: string | null;
  artwork_url: string | null;
  track_view_url: string | null;
  duration_ms: number | null;
  spotify_uri?: string | null;
  spotify_embed_url?: string | null;
  cached: boolean;
}

export interface DiscoverCapabilities {
  gemini_audio: boolean;
  soundhound_houndify: boolean;
  audd: boolean;
  google_hum_companion: boolean;
  notes: string[];
}

export interface DiscoverIdentifyRequest {
  mode: 'listen' | 'hum' | 'paste';
  audio_base64?: string | null;
  audio_mime_type?: string | null;
  query_text?: string | null;
  geocache_id?: string | null;
  auto_forge?: boolean;
  length?: number;
}

export interface DiscoverIdentifyResponse {
  recognized: boolean;
  artist: string | null;
  title: string | null;
  confidence: number;
  match_source: string;
  estimated_bpm: number | null;
  recommended_theme_id: string;
  recommended_genre_id: string;
  mood_summary: string;
  seed_tracks: string[];
  engine_used: string;
  latency_ms: number;
  forge_result: { playlist: Playlist; degraded: string[] } | null;
}

export interface AdvisorSuggestion {
  id: string;
  title: string;
  prompt: string;
  geocache_id: string;
  badge: string;
}

export interface AdvisorLiveResponse {
  reply_text: string;
  spoken_summary: string;
  transcript: string;
  actions_executed: Array<{ tool: string; label: string; detail: string }>;
  selected_geocache: Geocache | null;
  selected_theme_id: string | null;
  selected_genre_id: string | null;
  forge_result: { playlist: Playlist; degraded: string[] } | null;
  model_used: string;
  latency_ms: number;
}

export interface ProviderPairEntry {
  provider: string;
  paired: boolean;
  configured?: boolean;
  detail?: string | null;
  scopes_ok?: boolean | null;
  missing_scopes?: string[];
  expires_in_s?: number | null;
}

export interface SpotifyPairSummary {
  connected: boolean;
  paired: boolean;
  account: string | null;
  scopes_ok?: boolean | null;
  missing_scopes?: string[];
  detail?: string | null;
}

export interface PairStatusResponse {
  user_id: string | null;
  signed_in: boolean;
  providers?: ProviderPairEntry[];
  spotify: SpotifyPairSummary;
  lastfm: { connected: boolean; paired: boolean; account: string | null };
}

export interface SpotifyScopeState {
  connected: boolean;
  scopesOk: boolean;
  missingScopes: string[];
  needsRepair: boolean;
  detail: string | null;
}

export function getSpotifyScopeState(
  status: PairStatusResponse | null | undefined
): SpotifyScopeState {
  if (!status) {
    return {
      connected: false,
      scopesOk: true,
      missingScopes: [],
      needsRepair: false,
      detail: null,
    };
  }
  const sp = status.spotify;
  const providerEntry = Array.isArray(status.providers)
    ? status.providers.find((p) => p.provider === 'spotify')
    : undefined;
  const connected = Boolean(sp?.connected ?? sp?.paired ?? providerEntry?.paired);
  const rawMissing = Array.isArray(sp?.missing_scopes)
    ? sp.missing_scopes
    : Array.isArray(providerEntry?.missing_scopes)
      ? providerEntry.missing_scopes
      : [];
  const missingScopes = rawMissing.filter(
    (s): s is string => typeof s === 'string' && s.trim().length > 0
  );
  const rawScopesOk = sp?.scopes_ok ?? providerEntry?.scopes_ok;
  const scopesOk = !connected
    ? true
    : rawScopesOk === false
      ? false
      : missingScopes.length === 0;
  const detail = sp?.detail ?? providerEntry?.detail ?? null;
  return {
    connected,
    scopesOk,
    missingScopes,
    needsRepair: connected && !scopesOk,
    detail,
  };
}

export interface DataVizDashboard {
  summary_stats: {
    total_scrobbles_analyzed: number | null;
    avg_bpm: number | null;
    dominant_weather_theme: string | null;
    dominant_genre: string | null;
    pressure_sensitivity_index: number | null;
    loved_tracks_count?: number | null;
    loved_scrobbles_count?: number | null;
    last_scrobble_at?: string | null;
    last_synced_at?: string | null;
    lastfm_username?: string | null;
    is_seed_corpus?: boolean;
  };
  pressure_vs_bpm: Array<{
    pressure_hpa: number;
    bpm: number;
    energy: number;
    track_title: string;
    artist: string;
    theme_id: string;
  }>;
  weather_affinity_breakdown: Array<{
    theme_id: string;
    theme_name: string;
    scrobble_count: number;
    percentage: number;
    avg_bpm: number | null;
    top_artist: string | null;
  }>;
}

export interface ScrobbleSyncResponse {
  count: number;
  is_seed_corpus: boolean;
  cache_status: string;
  delta_added?: number;
  loved_tracks_count?: number;
  sync_warning?: string | null;
  analytics?: {
    total_scrobbles?: number;
    loved_tracks_count?: number;
    loved_scrobbles_count?: number;
    last_scrobble_at?: string | null;
    last_synced_at?: string | null;
    lastfm_username?: string | null;
  };
}

export interface NudgeDivergence {
  sky_dim: string;
  sonic_dim: string;
  base_value: number;
  delta: number;
  effective_value: number;
  direction?: 'amplified' | 'dampened' | 'reversed' | 'introduced' | string;
  summary?: string;
  // Legacy optional aliases
  base?: number;
  effective?: number;
}

export interface NudgeDiffResponse {
  title?: string;
  user_id: string;
  active?: boolean;
  matrix_version?: string;
  sky_dims?: string[];
  sonic_dims?: string[];
  sample_count: number;
  min_samples?: number;
  samples_until_active?: number;
  r2?: number[];
  mean_r2?: number;
  confidence: number;
  max_abs_delta?: number;
  updated_at?: string | null;
  base_matrix?: number[][];
  delta_matrix: number[][];
  effective_matrix?: number[][];
  divergences: NudgeDivergence[];
  summary_lines?: string[];
  // Legacy optional aliases
  samples?: number;
  top_divergences?: NudgeDivergence[];
  matrix_delta?: number[][];
}

export interface AlmanacHistoryEntry {
  id: string;
  title: string;
  subtitle?: string | null;
  theme_id?: string | null;
  genre_id?: string | null;
  track_count: number;
  created_at?: string | null;
  location_label?: string | null;
  pressure_trend_6h?: number | null;
  tracks_preview?: string[];
  tracks?: ScoredTrack[];
}

export interface AlmanacHistoryResponse {
  count?: number;
  entries?: AlmanacHistoryEntry[];
  items?: AlmanacHistoryEntry[];
  playlists?: AlmanacHistoryEntry[];
  degraded?: boolean;
  notes?: string[];
}

export interface DataVizQnAResponse {
  answer_text: string;
  spoken_summary: string;
  highlight_section: string;
  key_metric_badge: string;
  suggested_followups: string[];
  generated_sql?: string;
  model_used: string;
  latency_ms: number;
}

export type TokenGetter = () => Promise<string | null>;

class ApiClient {
  private getToken: TokenGetter = async () => null;

  setTokenGetter(fn: TokenGetter) {
    this.getToken = fn;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    if (!headers.has('Content-Type') && init.body && typeof init.body === 'string') {
      headers.set('Content-Type', 'application/json');
    }
    const token = await this.getToken().catch(() => null);
    if (token) {
      headers.set('Authorization', `Bearer ${token}`);
    }
    const res = await fetch(path, { ...init, headers });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const body = (await res.json()) as { detail?: string; message?: string };
        detail = body.detail || body.message || detail;
      } catch {
        // ignore non-json errors
      }
      throw new Error(detail);
    }
    const ctype = res.headers.get('content-type') || '';
    if (ctype.includes('image/svg+xml') || ctype.includes('text/')) {
      return (await res.text()) as unknown as T;
    }
    return (await res.json()) as T;
  }

  stageInit(
    params: {
      geocacheId?: string | null;
      themeId?: string | null;
      genreId?: string | null;
      scenario?: string | null;
      length?: number;
    } = {},
    signal?: AbortSignal
  ): Promise<StageInitResponse> {
    const q = new URLSearchParams();
    if (params.geocacheId) q.set('geocache_id', params.geocacheId);
    if (params.themeId) q.set('theme_id', params.themeId);
    if (params.genreId) q.set('genre_id', params.genreId);
    if (params.scenario) q.set('scenario', params.scenario);
    if (params.length) q.set('length', String(params.length));
    const qs = q.toString();
    return this.request<StageInitResponse>(`/api/stage/init${qs ? `?${qs}` : ''}`, { signal });
  }

  simulateSky(body: Record<string, unknown>, signal?: AbortSignal): Promise<SimulateResponse> {
    return this.request<SimulateResponse>('/api/sky/simulate', {
      method: 'POST',
      body: JSON.stringify(body),
      signal,
    });
  }

  forge(body: Record<string, unknown>): Promise<{ playlist: Playlist; degraded: string[] }> {
    return this.request<{ playlist: Playlist; degraded: string[] }>('/api/forge', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  audioPreview(artist: string, title: string): Promise<AudioPreviewResponse> {
    const q = new URLSearchParams({ artist, title });
    return this.request<AudioPreviewResponse>(`/api/audio/preview?${q.toString()}`);
  }

  postcardSvg(body: Record<string, unknown>): Promise<string> {
    return this.request<string>('/api/lab/postcard.svg', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  recordFeedback(
    playlistId: string,
    trackKey: string,
    signal: 'loved' | 'skipped'
  ): Promise<{ recorded: boolean; detail?: string }> {
    return this.request<{ recorded: boolean; detail?: string }>('/api/almanac/feedback', {
      method: 'POST',
      body: JSON.stringify({ playlist_id: playlistId, track_key: trackKey, signal }),
    });
  }

  publishForge(
    playlistId: string
  ): Promise<{ ok: boolean; playlist_id: string; public: boolean; share_path: string }> {
    return this.request<{ ok: boolean; playlist_id: string; public: boolean; share_path: string }>(
      `/api/forge/${encodeURIComponent(playlistId)}/share`,
      { method: 'POST' }
    );
  }

  advisorSuggestions(): Promise<AdvisorSuggestion[]> {
    return this.request<AdvisorSuggestion[]>('/api/advisor/suggestions');
  }

  advisorLive(body: {
    prompt: string;
    current_geocache_id?: string | null;
    current_theme_id?: string | null;
    current_genre_id?: string | null;
    auto_forge?: boolean;
  }): Promise<AdvisorLiveResponse> {
    return this.request<AdvisorLiveResponse>('/api/advisor/live', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  discoverCapabilities(): Promise<DiscoverCapabilities> {
    return this.request<DiscoverCapabilities>('/api/discover/capabilities');
  }

  discoverIdentify(body: DiscoverIdentifyRequest): Promise<DiscoverIdentifyResponse> {
    return this.request<DiscoverIdentifyResponse>('/api/discover/identify', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  pairStatus(): Promise<PairStatusResponse> {
    return this.request<PairStatusResponse>('/api/pair/status');
  }

  pairLastfmUsername(username: string): Promise<{ ok: boolean; message?: string }> {
    return this.request<{ ok: boolean; message?: string }>('/api/pair/lastfm/username', {
      method: 'POST',
      body: JSON.stringify({ username }),
    });
  }

  startSpotifyPair(
    returnTo?: string,
    opts?: { showDialog?: boolean }
  ): Promise<{ authorize_url?: string; url?: string }> {
    const body: Record<string, unknown> = {};
    if (returnTo) body.return_to = returnTo;
    if (opts?.showDialog) body.show_dialog = true;
    return this.request<{ authorize_url?: string; url?: string }>('/api/pair/spotify/start', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  disconnectProvider(provider: 'spotify' | 'lastfm'): Promise<{ ok: boolean }> {
    return this.request<{ ok: boolean }>(`/api/pair/${provider}/disconnect`, {
      method: 'POST',
    });
  }

  almanacHistory(limit = 20): Promise<AlmanacHistoryResponse> {
    return this.request<AlmanacHistoryResponse>(`/api/almanac/history?limit=${limit}`);
  }

  almanacNudgeDiff(): Promise<NudgeDiffResponse> {
    return this.request<NudgeDiffResponse>('/api/almanac/nudge-diff');
  }

  datavizDashboard(): Promise<DataVizDashboard> {
    return this.request<DataVizDashboard>('/api/dataviz/dashboard');
  }

  syncScrobbles(lastfmUser?: string | null, opts?: { source?: 'spotify' | 'lastfm' }): Promise<ScrobbleSyncResponse> {
    const params = new URLSearchParams();
    const clean = (lastfmUser ?? '').trim();
    if (clean) params.set('lastfm_user', clean);
    if (opts?.source) params.set('source', opts.source);
    const qs = params.toString();
    return this.request<ScrobbleSyncResponse>(`/api/almanac/scrobbles/sync${qs ? `?${qs}` : ''}`, {
      method: 'POST',
    });
  }

  datavizQna(question: string): Promise<DataVizQnAResponse> {
    return this.request<DataVizQnAResponse>('/api/dataviz/qna', {
      method: 'POST',
      body: JSON.stringify({ question, voice_mode: false }),
    });
  }

  telemetrySurface(): Promise<A2uiEnvelope[]> {
    return this.request<A2uiEnvelope[]>('/api/surfaces/telemetry');
  }
}

export const api = new ApiClient();
