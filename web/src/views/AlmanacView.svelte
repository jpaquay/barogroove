<script lang="ts">
  import { onMount } from 'svelte';
  import {
    api,
    type AlmanacHistoryEntry,
    type DataVizDashboard,
    type DataVizQnAResponse,
    type NudgeDiffResponse,
    type ScrobbleSyncResponse,
  } from '../lib/api';
  import { bgStore } from '../lib/stores.svelte';

  let loading = $state(false);
  let dashboard = $state<DataVizDashboard | null>(null);
  let nudgeDiff = $state<NudgeDiffResponse | null>(null);
  let history = $state<AlmanacHistoryEntry[]>([]);
  let errorMsg = $state<string | null>(null);

  let syncBusy = $state(false);
  let manualHandle = $state('');
  let syncNotice = $state<{ tone: 'ok' | 'warn' | 'err'; text: string } | null>(null);

  let qnaPrompt = $state('');
  let qnaBusy = $state(false);
  let qnaReply = $state<DataVizQnAResponse | null>(null);

  const pairedLastfmHandle = $derived(
    (
      manualHandle ||
      bgStore.pairStatus?.lastfm?.account ||
      dashboard?.summary_stats?.lastfm_username ||
      ''
    ).trim()
  );

  function formatUtcShort(raw: string | null | undefined): string {
    if (!raw) return '—';
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return raw;
    return d.toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
  }

  async function loadAlmanac() {
    loading = true;
    errorMsg = null;
    try {
      const [dash, nudge, hist] = await Promise.all([
        api.datavizDashboard(),
        api.almanacNudgeDiff(),
        api.almanacHistory(12),
      ]);
      dashboard = dash;
      nudgeDiff = nudge;
      history = hist.entries ?? hist.items ?? hist.playlists ?? [];
    } catch (err) {
      errorMsg = err instanceof Error ? err.message : 'Sign in required to read Almanac.';
    } finally {
      loading = false;
    }
  }

  async function refreshAndSync() {
    if (syncBusy) return;
    syncBusy = true;
    syncNotice = null;
    try {
      const targetHandle =
        manualHandle.trim() ||
        bgStore.pairStatus?.lastfm?.account ||
        dashboard?.summary_stats?.lastfm_username ||
        null;
      const syncOpts =
        !targetHandle && bgStore.pairStatus?.spotify?.connected
          ? { source: 'spotify' as const }
          : undefined;
      const res: ScrobbleSyncResponse = syncOpts
        ? await api.syncScrobbles(targetHandle, syncOpts)
        : await api.syncScrobbles(targetHandle);
      await loadAlmanac();
      if (res.sync_warning) {
        syncNotice = { tone: 'warn', text: res.sync_warning };
      } else {
        const added = res.delta_added ?? 0;
        const total = res.analytics?.total_scrobbles ?? dashboard?.summary_stats.total_scrobbles_analyzed ?? 0;
        const loved = res.loved_tracks_count ?? res.analytics?.loved_tracks_count ?? 0;
        syncNotice = {
          tone: 'ok',
          text:
            added > 0
              ? `Synced +${added.toLocaleString()} new scrobbles · ${total.toLocaleString()} total · ${loved.toLocaleString()} loved tracks.`
              : `Almanac up to date · ${total.toLocaleString()} scrobbles · ${loved.toLocaleString()} loved tracks.`,
        };
      }
    } catch (err) {
      syncNotice = {
        tone: 'err',
        text: err instanceof Error ? err.message : 'Sync failed.',
      };
    } finally {
      syncBusy = false;
    }
  }

  onMount(() => {
    if (bgStore.auth.uid) {
      void loadAlmanac();
    }
  });

  async function askQna() {
    if (!qnaPrompt.trim()) return;
    qnaBusy = true;
    try {
      qnaReply = await api.datavizQna(qnaPrompt.trim());
    } catch (err) {
      errorMsg = err instanceof Error ? err.message : 'QnA failed';
    } finally {
      qnaBusy = false;
    }
  }

  const SKY_LABELS = ['dP/6h', 'Pσ', 'Tσ', 'Sun', 'Gold', 'Gust', 'Cloud', 'Rain', 'Day'];
  const SONIC_LABELS = ['Val', 'En', 'BPM', 'Acou', 'Dens', 'Grit', 'Spac'];

  const scatterPoints = $derived.by(() => {
    const pts = dashboard?.pressure_vs_bpm ?? [];
    if (pts.length === 0) return [];
    const minP = Math.min(...pts.map((p) => p.pressure_hpa));
    const maxP = Math.max(...pts.map((p) => p.pressure_hpa));
    const spanP = Math.max(1, maxP - minP);
    return pts.slice(0, 60).map((p) => ({
      x: 24 + ((p.pressure_hpa - minP) / spanP) * 292,
      y: 120 - (Math.max(50, Math.min(180, p.bpm)) - 50) * (100 / 130),
      label: `${p.artist} — ${p.track_title} (${p.pressure_hpa.toFixed(1)} hPa, ${p.bpm} BPM)`,
      energy: p.energy,
    }));
  });
</script>

<div class="almanac-wrap">
  {#if !bgStore.auth.uid}
    <section class="panel empty-panel">
      <span class="mono tag">PERSONAL ARCHIVE & BIGQUERY QNA</span>
      <h2>{bgStore.t.almanacEmptyTitle}</h2>
      <p>{bgStore.t.almanacEmptyBody}</p>
      <button type="button" class="btn-hw btn-primary" onclick={() => (bgStore.settingsOpen = true)}>
        Open {bgStore.t.settingsBtn}
      </button>
    </section>
  {:else if loading && !dashboard}
    <section class="panel empty-panel mono" role="status" aria-live="polite">LOADING ALMANAC & 9×7 RIDGE DELTA...</section>
  {:else if errorMsg && !dashboard}
    <section class="panel empty-panel" role="alert">
      <p>{errorMsg}</p>
      <button type="button" class="btn-hw" onclick={loadAlmanac}>Retry</button>
    </section>
  {:else if dashboard}
    <h2 class="sr-only">Personal Sonic Almanac</h2>
    <!-- Freshness & Interactive Refresh Bar -->
    <section class="panel sync-bar" aria-label="Almanac Freshness and Sync">
      <div class="sync-meta">
        <div class="sync-badges">
          <span class="mono tag-pill" class:seed={dashboard.summary_stats.is_seed_corpus}>
            {#if pairedLastfmHandle}
              @{pairedLastfmHandle}
            {:else if dashboard.summary_stats.is_seed_corpus}
              SEED CORPUS PREVIEW
            {:else}
              PERSONAL ARCHIVE
            {/if}
          </span>
          <span class="mono freshness-txt">
            Latest scrobble: <strong>{formatUtcShort(dashboard.summary_stats.last_scrobble_at)}</strong>
          </span>
          {#if dashboard.summary_stats.last_synced_at}
            <span class="mono freshness-txt">
              Synced: {formatUtcShort(dashboard.summary_stats.last_synced_at)}
            </span>
          {/if}
        </div>
      </div>
      <div class="sync-controls">
        {#if !bgStore.pairStatus?.lastfm?.account && !dashboard.summary_stats.lastfm_username}
          <label class="sr-only" for="almanac-sync-handle">Last.fm username to sync</label>
          <input
            id="almanac-sync-handle"
            type="text"
            class="sync-handle-input mono"
            bind:value={manualHandle}
            placeholder="Last.fm username"
            aria-label="Last.fm username to sync"
          />
        {/if}
        <button
          type="button"
          class="btn-hw btn-primary"
          disabled={syncBusy}
          onclick={refreshAndSync}
        >
          <span aria-hidden="true">↻</span>
          <span>{syncBusy ? bgStore.t.syncingAlmanac : bgStore.t.refreshAlmanac}</span>
        </button>
      </div>
    </section>

    {#if syncNotice}
      <div
        class="panel sync-notice"
        class:warn={syncNotice.tone === 'warn'}
        class:err={syncNotice.tone === 'err'}
        role={syncNotice.tone === 'err' ? 'alert' : 'status'}
        aria-live="polite"
      >
        <span>{syncNotice.text}</span>
        <button type="button" class="btn-hw" onclick={() => (syncNotice = null)}>Dismiss</button>
      </div>
    {/if}

    <!-- KPI Strip -->
    <section class="kpi-grid">
      <div class="panel kpi interactive-lift">
        <span class="mono lbl">SCROBBLES</span>
        <strong>{dashboard.summary_stats.total_scrobbles_analyzed?.toLocaleString() ?? '—'}</strong>
      </div>
      <div class="panel kpi interactive-lift">
        <span class="mono lbl">{bgStore.t.lovedTracks}</span>
        <strong>{dashboard.summary_stats.loved_tracks_count?.toLocaleString() ?? '—'}</strong>
        {#if (dashboard.summary_stats.loved_scrobbles_count ?? 0) > 0}
          <span class="mono kpi-sub">
            {dashboard.summary_stats.loved_scrobbles_count?.toLocaleString()} loved plays
          </span>
        {/if}
      </div>
      <div class="panel kpi interactive-lift">
        <span class="mono lbl">AVG BPM</span>
        <strong>{dashboard.summary_stats.avg_bpm?.toFixed(1) ?? '—'}</strong>
      </div>
      <div class="panel kpi interactive-lift">
        <span class="mono lbl">PRESSURE |r|</span>
        <strong>{dashboard.summary_stats.pressure_sensitivity_index?.toFixed(3) ?? '—'}</strong>
      </div>
      <div class="panel kpi interactive-lift">
        <span class="mono lbl">TOP THEME</span>
        <strong>{dashboard.summary_stats.dominant_weather_theme ?? '—'}</strong>
      </div>
    </section>

    <!-- 9x7 Nudge Diff & Pressure vs BPM -->
    <div class="split-row">
      {#if nudgeDiff}
        {@const sampleCount = nudgeDiff.sample_count ?? nudgeDiff.samples ?? 0}
        {@const confidence = nudgeDiff.confidence ?? 0}
        {@const deltaMatrix = nudgeDiff.delta_matrix ?? nudgeDiff.matrix_delta}
        {@const divergences = nudgeDiff.divergences ?? nudgeDiff.top_divergences ?? []}
        <section class="panel card-pad">
          <h3 class="mono lbl">9×7 RIDGE NUDGE DIFF ({sampleCount} samples · conf {confidence.toFixed(2)})</h3>
          {#if deltaMatrix && deltaMatrix.length === 9}
            <div class="heatmap-wrap" role="img" aria-label="9x7 Sky to Sonic Ridge Regression Heatmap">
              <div class="hm-row hm-head mono">
                <span></span>
                {#each SONIC_LABELS as sl}
                  <span>{sl}</span>
                {/each}
              </div>
              {#each deltaMatrix as row, rIdx}
                <div class="hm-row mono">
                  <span class="hm-y">{SKY_LABELS[rIdx]}</span>
                  {#each row as cell}
                    {@const mag = Math.min(1, Math.abs(cell) / 0.2)}
                    <span
                      class="hm-cell"
                      title={`${SKY_LABELS[rIdx]}: ${cell >= 0 ? '+' : ''}${cell.toFixed(3)}`}
                      style:background={cell >= 0
                        ? `rgba(0, 212, 170, ${0.12 + mag * 0.72})`
                        : `rgba(255, 107, 74, ${0.12 + mag * 0.72})`}
                    >
                      {cell >= 0 ? '+' : ''}{cell.toFixed(2)}
                    </span>
                  {/each}
                </div>
              {/each}
            </div>
          {/if}
          {#if divergences.length > 0}
            <div class="diff-list">
              {#each divergences.slice(0, 6) as d}
                {@const baseVal = d.base_value ?? d.base}
                {@const effVal = d.effective_value ?? d.effective}
                <div class="diff-row mono" title={d.summary ?? ''}>
                  <span>
                    {d.sky_dim} → {d.sonic_dim}
                    {#if baseVal != null && effVal != null}
                      <span class="muted">({baseVal.toFixed(2)} → {effVal.toFixed(2)})</span>
                    {/if}
                  </span>
                  <span style:color={d.delta >= 0 ? 'var(--accent-sky)' : 'var(--accent-orange)'}>
                    {d.delta >= 0 ? '+' : ''}{d.delta.toFixed(3)}
                  </span>
                </div>
              {/each}
            </div>
          {:else}
            {@const minSamples = nudgeDiff.min_samples ?? 12}
            {@const remaining = nudgeDiff.samples_until_active ?? Math.max(0, minSamples - sampleCount)}
            {@const pct = Math.min(100, Math.round((sampleCount / Math.max(1, minSamples)) * 100))}
            <div class="nudge-cold-box">
              <div class="nudge-cold-head mono">
                <span>ALMANAC TRAINING PROGRESS</span>
                <span>{sampleCount} / {minSamples} votes</span>
              </div>
              <div class="affinity-bar-track">
                <div class="affinity-bar-fill nudge-fill" style:width={`${Math.max(4, pct)}%`}></div>
              </div>
              <p class="muted">
                {#if remaining > 0}
                  Cold start: {remaining} more love/skip votes needed on Stage ♥/✕ buttons to activate 9×7 personalization (separate from historical Last.fm scrobbles).
                {:else}
                  No non-zero divergences recorded yet.
                {/if}
              </p>
              <button type="button" class="btn-hw" onclick={() => bgStore.navigate('stage')}>
                Vote on Stage →
              </button>
            </div>
          {/if}
        </section>
      {/if}

      <section class="panel card-pad">
        <h3 class="mono lbl">PRESSURE VS BPM & WEATHER AFFINITY</h3>
        {#if scatterPoints.length > 0}
          <svg viewBox="0 0 340 140" class="scatter-svg" role="img" aria-label="Barometric pressure versus track BPM scatter plot">
            <line x1="24" y1="120" x2="316" y2="120" stroke="var(--border-hairline)" />
            <line x1="24" y1="16" x2="24" y2="120" stroke="var(--border-hairline)" />
            {#each scatterPoints as pt}
              <circle
                cx={pt.x}
                cy={pt.y}
                r={3 + pt.energy * 3}
                fill="var(--accent-sky)"
                opacity="0.82"
              >
                <title>{pt.label}</title>
              </circle>
            {/each}
            <text x="24" y="135" class="axis-lbl">LOW hPa</text>
            <text x="316" y="135" text-anchor="end" class="axis-lbl">HIGH hPa</text>
          </svg>
        {/if}
        <div class="affinity-list">
          {#each dashboard.weather_affinity_breakdown.slice(0, 8) as w}
            <div class="affinity-item" data-pad-theme={w.theme_id}>
              <div class="affinity-top">
                <span class="affinity-name">
                  <span class="affinity-dot"></span>
                  {w.theme_name}
                </span>
                <span class="mono">{w.percentage.toFixed(1)}% ({w.scrobble_count.toLocaleString()})</span>
              </div>
              <div class="affinity-bar-track">
                <div
                  class="affinity-bar-fill"
                  style:width={`${Math.max(3, Math.min(100, w.percentage * 2.8))}%`}
                ></div>
              </div>
            </div>
          {/each}
        </div>
      </section>
    </div>

    <!-- BigQuery Data QnA -->
    <section class="panel card-pad">
      <h3 class="mono lbl">BIGQUERY DATA QNA (GEMINI 4 NEON)</h3>
      <form
        class="qna-form"
        onsubmit={(e) => {
          e.preventDefault();
          void askQna();
        }}
      >
        <label class="sr-only" for="almanac-qna-input">{bgStore.t.almanacQnaLabel}</label>
        <input
          id="almanac-qna-input"
          type="text"
          bind:value={qnaPrompt}
          placeholder="Ask about your BPM vs pressure, top rainy artists..."
          aria-label={bgStore.t.almanacQnaLabel}
        />
        <button type="submit" class="btn-hw btn-primary" disabled={qnaBusy}>
          {qnaBusy ? 'Querying...' : 'Ask'}
        </button>
      </form>
      {#if qnaReply}
        <div class="qna-answer" role="status" aria-live="polite">
          <div class="mono badge-row">
            <span>{qnaReply.key_metric_badge}</span>
            <span>{qnaReply.model_used} · {Math.round(qnaReply.latency_ms)} ms</span>
          </div>
          <p>{qnaReply.answer_text}</p>
          {#if qnaReply.generated_sql}
            <details>
              <summary class="mono">SOURCE SQL</summary>
              <pre class="mono">{qnaReply.generated_sql}</pre>
            </details>
          {/if}
        </div>
      {/if}
    </section>

    {#if history.length > 0}
      <section class="panel card-pad">
        <h3 class="mono lbl">RECENT FORGED SETS</h3>
        <div class="diff-list">
          {#each history as item}
            <div class="diff-row">
              <span>{item.title}</span>
              <span class="mono">{item.track_count ?? item.tracks?.length ?? 0} tracks</span>
            </div>
          {/each}
        </div>
      </section>
    {/if}
  {/if}

  <!-- Offline Saved Decks (always available even when signed out) -->
  <section class="panel card-pad">
    <h3 class="mono lbl">OFFLINE SAVED DECKS ({bgStore.offlineDecks.length})</h3>
    {#if bgStore.offlineDecks.length === 0}
      <p class="muted">No sets saved locally yet. Click "Save Offline" on any forged playlist.</p>
    {:else}
      <div class="diff-list">
        {#each bgStore.offlineDecks as deck}
          <div class="diff-row">
            <span>{deck.title}</span>
            <span class="mono">{deck.tracks.length} tracks · {deck.theme_id}</span>
          </div>
        {/each}
      </div>
    {/if}
  </section>
</div>

<style>
  .almanac-wrap {
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .empty-panel,
  .card-pad {
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .sync-bar {
    padding: 12px 16px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }
  .sync-badges {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
  }
  .tag-pill {
    font-size: 11px;
    font-weight: 700;
    padding: 4px 10px;
    border-radius: var(--radius-pill);
    background: var(--accent-sky-soft);
    color: var(--accent-sky);
  }
  .tag-pill.seed {
    background: var(--accent-gold-soft);
    color: var(--accent-gold);
  }
  .freshness-txt {
    font-size: 11.5px;
    color: var(--ink-secondary);
  }
  .sync-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  .sync-handle-input {
    min-height: 40px;
    padding: 0 11px;
    border-radius: 8px;
    border: 1px solid var(--border-input);
    background: var(--bg-sunken);
    color: var(--ink-primary);
    font-size: 12px;
  }
  .sync-notice {
    padding: 11px 14px;
    border-color: var(--accent-green);
    background: var(--accent-green-soft);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    font-size: 13px;
  }
  .sync-notice.warn {
    border-color: var(--accent-gold);
    background: var(--accent-gold-soft);
  }
  .sync-notice.err {
    border-color: var(--accent-rose);
    background: var(--accent-rose-soft);
  }
  .tag,
  .lbl {
    margin: 0;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--ink-secondary);
  }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 10px;
  }
  @media (max-width: 860px) {
    .kpi-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
  .kpi {
    padding: 14px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .kpi strong {
    font-size: 20px;
  }
  .kpi-sub {
    font-size: 10.5px;
    color: var(--accent-secondary);
  }
  .split-row {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
  }
  @media (max-width: 760px) {
    .split-row {
      grid-template-columns: 1fr;
    }
  }
  .diff-list {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .diff-row {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    font-size: 13px;
    padding: 5px 0;
    border-bottom: 1px solid var(--border-hairline);
  }
  .affinity-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .affinity-item {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .affinity-top {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    font-size: 13px;
  }
  .affinity-name {
    display: inline-flex;
    align-items: center;
    gap: 7px;
  }
  .affinity-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--theme-accent);
    box-shadow: 0 0 6px var(--theme-glow);
  }
  .affinity-bar-track {
    height: 5px;
    border-radius: 99px;
    background: var(--bg-sunken);
    overflow: hidden;
  }
  .affinity-bar-fill {
    height: 100%;
    border-radius: 99px;
    background: linear-gradient(90deg, var(--theme-accent), var(--theme-accent-2));
  }
  .nudge-cold-box {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 12px;
    border-radius: var(--radius-module);
    background: var(--bg-sunken);
    border: 1px solid var(--border-hairline);
  }
  .nudge-cold-head {
    display: flex;
    justify-content: space-between;
    font-size: 10.5px;
    font-weight: 700;
    color: var(--accent-sky);
  }
  .nudge-fill {
    background: linear-gradient(90deg, var(--accent-primary), var(--accent-secondary));
  }
  .qna-form {
    display: flex;
    gap: 8px;
  }
  .qna-form input {
    flex: 1;
    min-height: 40px;
    padding: 0 12px;
    border-radius: 8px;
    border: 1px solid var(--border-input);
    background: var(--bg-sunken);
    color: var(--ink-primary);
  }
  .qna-answer {
    background: var(--bg-sunken);
    padding: 12px;
    border-radius: 8px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .badge-row {
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    color: var(--accent-sky);
  }
  pre {
    overflow-x: auto;
    font-size: 11px;
    background: var(--bg-canvas);
    padding: 8px;
    border-radius: 6px;
  }
  .muted {
    margin: 0;
    font-size: 13px;
    color: var(--ink-secondary);
  }
  .heatmap-wrap {
    display: flex;
    flex-direction: column;
    gap: 3px;
    overflow-x: auto;
  }
  .hm-row {
    display: grid;
    grid-template-columns: 44px repeat(7, minmax(36px, 1fr));
    gap: 3px;
    font-size: 10px;
    align-items: center;
  }
  .hm-head {
    color: var(--ink-muted);
    text-align: center;
  }
  .hm-y {
    color: var(--ink-secondary);
  }
  .hm-cell {
    text-align: center;
    padding: 4px 2px;
    border-radius: 4px;
    color: var(--ink-primary);
  }
  .scatter-svg {
    width: 100%;
    height: auto;
    background: var(--bg-sunken);
    border-radius: 8px;
  }
  .axis-lbl {
    fill: var(--ink-muted);
    font-family: var(--font-mono);
    font-size: 9px;
  }
</style>
