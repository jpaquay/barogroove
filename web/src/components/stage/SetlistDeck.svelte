<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api } from '../../lib/api';
  import { previewPlayer, type PlayerSnapshot } from '../../lib/audio/player';
  import { bgStore } from '../../lib/stores.svelte';

  let snap = $state<PlayerSnapshot>({
    index: 0,
    playing: false,
    loading: false,
    progress: 0,
    currentTimeSec: 0,
    durationSec: 30,
    previewUrl: null,
    artworkUrl: null,
    previewSource: 'none',
    spotifyUri: null,
    spotifyEmbedUrl: null,
    error: null,
  });

  let postcardSvg = $state<string | null>(null);
  let postcardOpen = $state(false);
  let postcardBusy = $state(false);
  let playerPreference = $state<'auto' | 'spotify' | 'sample'>('auto');
  let embedScope = $state<'playlist' | 'track'>('playlist');
  let copyNotice = $state<string | null>(null);
  let shareBusy = $state(false);
  let voteToast = $state<string | null>(null);
  let voteToastTimer: ReturnType<typeof setTimeout> | null = null;

  const unsub = previewPlayer.subscribe((next) => {
    snap = next;
  });

  onDestroy(() => {
    unsub();
  });

  onMount(() => {
    const onKey = (ev: KeyboardEvent) => {
      const target = ev.target as HTMLElement | null;
      if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;
      if (ev.code === 'Space') {
        ev.preventDefault();
        void previewPlayer.togglePlay();
      } else if (ev.code === 'ArrowLeft' && ev.shiftKey) {
        ev.preventDefault();
        previewPlayer.prev();
      } else if (ev.code === 'ArrowRight' && ev.shiftKey) {
        ev.preventDefault();
        previewPlayer.next();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  const activeTrack = $derived(bgStore.playlist?.tracks?.[snap.index] ?? null);

  const targetBpm = $derived.by(() => {
    const sonic = bgStore.playlist?.sonic_target;
    if (!sonic) return null;
    if (typeof sonic.tempo_bpm === 'number' && sonic.tempo_bpm > 0) {
      return Math.round(sonic.tempo_bpm);
    }
    if (typeof sonic.tempo === 'number') {
      return Math.round(62 + Math.max(0, Math.min(1, sonic.tempo)) * 96);
    }
    return null;
  });

  const moodMeters = $derived.by(() => {
    const sonic = bgStore.playlist?.sonic_target;
    if (!sonic) return [];
    const specs: Array<{ key: string; label: string; color: string }> = [
      { key: 'valence', label: 'VALENCE', color: '#facc15' },
      { key: 'energy', label: 'ENERGY', color: '#ff6b4a' },
      { key: 'acousticness', label: 'ACOUSTIC', color: '#00d4aa' },
      { key: 'grit', label: 'GRIT', color: '#bd00ff' },
      { key: 'spatiality', label: 'SPACE', color: '#474dff' },
    ];
    return specs
      .filter((s) => typeof sonic[s.key] === 'number')
      .map((s) => ({
        ...s,
        pct: Math.round(Math.max(0, Math.min(1, Number(sonic[s.key]))) * 100),
      }));
  });

  const isLightTheme = $derived(bgStore.activePaletteLabel() === 'daylight');

  const playlistEmbedUrl = $derived.by(() => {
    const plUrl = bgStore.playlist?.sink?.external_url;
    if (plUrl && plUrl.includes('open.spotify.com/playlist/')) {
      const id = plUrl.split('open.spotify.com/playlist/')[1]?.split('?')[0];
      if (id) {
        return `https://open.spotify.com/embed/playlist/${id}${isLightTheme ? '' : '?theme=0'}`;
      }
    }
    return null;
  });

  const trackEmbedUrl = $derived.by(() => {
    const uri = activeTrack?.track.spotify_uri || snap.spotifyUri;
    if (uri?.startsWith('spotify:track:')) {
      const id = uri.slice('spotify:track:'.length);
      return `https://open.spotify.com/embed/track/${id}${isLightTheme ? '' : '?theme=0'}`;
    }
    if (snap.spotifyEmbedUrl) {
      return isLightTheme ? snap.spotifyEmbedUrl : `${snap.spotifyEmbedUrl}?theme=0`;
    }
    return null;
  });

  const activeSpotifyEmbedUrl = $derived.by(() => {
    if (embedScope === 'track' && trackEmbedUrl) return trackEmbedUrl;
    if (playlistEmbedUrl) return playlistEmbedUrl;
    return trackEmbedUrl;
  });

  const useSpotifyDefault = $derived(
    Boolean(activeSpotifyEmbedUrl) && playerPreference !== 'sample'
  );

  async function handleVote(trackKey: string, signal: 'loved' | 'skipped') {
    await bgStore.voteTrack(trackKey, signal);
    voteToast = bgStore.lastVoteNotice;
    if (voteToastTimer) clearTimeout(voteToastTimer);
    voteToastTimer = setTimeout(() => {
      voteToast = null;
    }, 2800);
  }

  async function openPostcard() {
    if (!bgStore.playlist) return;
    postcardOpen = true;
    postcardBusy = true;
    try {
      const pts = (bgStore.forecast?.trajectory ?? []).map((p) => p.pressure_hpa);
      postcardSvg = await api.postcardSvg({
        sky: bgStore.skySliders,
        theme_id: bgStore.playlist.theme_id,
        genre_id: bgStore.playlist.genre_id,
        title: bgStore.playlist.title,
        headline: bgStore.playlist.rationale.headline,
        location_label: bgStore.geocache?.label || 'Brussels',
        pressure_series: pts.length >= 2 ? pts : undefined,
      });
    } catch {
      postcardSvg = null;
    } finally {
      postcardBusy = false;
    }
  }

  function downloadSvg() {
    if (!postcardSvg || !bgStore.playlist) return;
    const blob = new Blob([postcardSvg], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${bgStore.playlist.id}-barograph.svg`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function downloadM3u() {
    const pl = bgStore.playlist;
    if (!pl) return;
    const body =
      pl.sink?.payload ||
      [
        '#EXTM3U',
        ...pl.tracks.map((st) => `#EXTINF:-1,${st.track.artist} - ${st.track.title}`),
      ].join('\n');
    const blob = new Blob([body], { type: 'audio/x-mpegurl;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${pl.id}.m3u8`;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function copyShareUrl() {
    if (!bgStore.playlist || shareBusy) return;
    shareBusy = true;
    copyNotice = null;
    try {
      const published = await api.publishForge(bgStore.playlist.id);
      const sharePath = published.share_path || `/share/${bgStore.playlist.id}`;
      const url = `${window.location.origin}${sharePath}`;
      try {
        await navigator.clipboard.writeText(url);
        copyNotice = 'Copied share link!';
        setTimeout(() => (copyNotice = null), 2000);
      } catch {
        copyNotice = url;
      }
    } catch (err) {
      copyNotice =
        err instanceof Error && err.message ? err.message : 'Sign in to publish a share link.';
    } finally {
      shareBusy = false;
    }
  }
</script>

<section class="panel deck-card" aria-label="Setlist Audio Deck">
  {#if bgStore.loadingStage && !bgStore.playlist}
    <div class="deck-skeleton" role="status" aria-live="polite" aria-label="Syncing Brussels sky and setlist">
      <div class="deck-skel-head">
        <span class="mono tag">SYNCING SETLIST DECK</span>
        <span class="mono deck-skel-pill">BRUSSELS</span>
      </div>
      <div class="deck-skel-bar lg" aria-hidden="true"></div>
      <div class="deck-skel-bar md" aria-hidden="true"></div>
      <div class="deck-skel-bar" aria-hidden="true"></div>
      <div class="deck-skel-bar short" aria-hidden="true"></div>
    </div>
  {:else if bgStore.playlist}
    <header class="deck-header" data-pad-theme={bgStore.playlist.theme_id}>
      <div class="title-block">
        <span class="mono tag" style:color="var(--theme-accent)">
          {bgStore.playlist.theme_id.replaceAll('_', ' ').toUpperCase()} · {bgStore.playlist.tracks.length} TRACKS
          {#if targetBpm}· ~{targetBpm} BPM{/if}
        </span>
        <h2>{bgStore.playlist.title}</h2>
        <p class="rationale-body">{bgStore.playlist.rationale.body}</p>
      </div>
      <div class="deck-actions">
        <button type="button" class="btn-hw" onclick={openPostcard}>{bgStore.t.postcard}</button>
        <button type="button" class="btn-hw" onclick={() => bgStore.saveCurrentOffline()}>
          {bgStore.isCurrentSavedOffline() ? bgStore.t.savedOffline : bgStore.t.saveOffline}
        </button>
        <button type="button" class="btn-hw" onclick={downloadM3u}>{bgStore.t.exportM3u}</button>
      </div>
    </header>

    {#if moodMeters.length > 0}
      <div class="sonic-dna-strip" aria-label="Sonic DNA signature">
        <span class="mono dna-title">SONIC DNA</span>
        <div class="dna-meters">
          {#each moodMeters as m}
            <div class="dna-item" title={`${m.label}: ${m.pct}%`}>
              <span class="mono dna-lbl">{m.label}</span>
              <div class="dna-track">
                <div class="dna-fill" style:width={`${m.pct}%`} style:background={m.color}></div>
              </div>
              <span class="mono dna-val">{m.pct}%</span>
            </div>
          {/each}
        </div>
      </div>
    {/if}

    <!-- Audio Player Console: Spotify Embed default when available, 30s Sample fallback -->
    <div class="player-mode-bar">
      <div class="mode-pills" role="group" aria-label="Playback source">
        {#if activeSpotifyEmbedUrl}
          <button
            type="button"
            class="mode-btn mono"
            class:active={useSpotifyDefault}
            onclick={() => {
              playerPreference = 'spotify';
              previewPlayer.pause();
            }}
          >
            Spotify Embed
          </button>
          <button
            type="button"
            class="mode-btn mono"
            class:active={!useSpotifyDefault}
            onclick={() => (playerPreference = 'sample')}
          >
            30s Sample
          </button>
          {#if useSpotifyDefault && playlistEmbedUrl && trackEmbedUrl}
            <button
              type="button"
              class="mode-btn mono"
              onclick={() => (embedScope = embedScope === 'playlist' ? 'track' : 'playlist')}
            >
              {embedScope === 'playlist' ? 'Switch to Active Track' : 'Switch to Full Playlist'}
            </button>
          {/if}
        {:else}
          <span class="mono mode-fallback-badge">30s Sample Fallback</span>
        {/if}
      </div>
      {#if bgStore.playlist.sink?.external_url}
        <a
          class="chip-link mono"
          href={bgStore.playlist.sink.external_url}
          target="_blank"
          rel="noopener noreferrer"
        >
          Open in Spotify ↗
        </a>
      {/if}
    </div>

    {#if useSpotifyDefault && activeSpotifyEmbedUrl}
      <iframe
        title="Spotify Player"
        src={activeSpotifyEmbedUrl}
        width="100%"
        height={embedScope === 'playlist' && playlistEmbedUrl ? 352 : 152}
        frameborder="0"
        allow="autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture"
        loading="lazy"
        style="border-radius: 10px;"
      ></iframe>
    {:else if activeTrack}
      <div class="now-playing">
        <div class="art-box">
          {#if snap.artworkUrl}
            <img src={snap.artworkUrl} alt={`${activeTrack.track.title} artwork`} />
          {:else}
            <span class="mono art-fallback">♪</span>
          {/if}
        </div>
        <div class="np-meta">
          <div class="np-title-row">
            <span class="np-title">{activeTrack.track.title}</span>
            <span class="eq-bars" class:paused={!snap.playing} aria-hidden="true">
              <span></span><span></span><span></span><span></span>
            </span>
          </div>
          <div class="np-artist">{activeTrack.track.artist}</div>
          <div class="np-why">{activeTrack.why}</div>
          <div class="progress-bar">
            <div class="progress-fill" style:width={`${Math.round(snap.progress * 100)}%`}></div>
          </div>
          <div class="np-sub mono">
            <span>
              {snap.loading
                ? 'Resolving preview...'
                : snap.previewUrl
                  ? `30s Preview (${snap.previewSource})`
                  : 'No 30s preview · try Spotify / Last.fm'}
            </span>
            {#if snap.error}<span class="err">{snap.error}</span>{/if}
          </div>
        </div>
        <div class="transport">
          <button type="button" class="btn-hw t-btn" aria-label="Previous track" onclick={() => previewPlayer.prev()}>
            ⏮
          </button>
          <button
            type="button"
            class="btn-hw btn-primary t-btn"
            aria-label={snap.playing ? 'Pause preview' : 'Play preview'}
            onclick={() => previewPlayer.togglePlay()}
          >
            {snap.playing ? '⏸' : '▶'}
          </button>
          <button type="button" class="btn-hw t-btn" aria-label="Next track" onclick={() => previewPlayer.next()}>
            ⏭
          </button>
        </div>
      </div>
    {/if}

    {#if voteToast}
      <div class="vote-toast mono" role="status">{voteToast}</div>
    {/if}

    <!-- Tracklist -->
    <ol class="track-list">
      {#each bgStore.playlist.tracks as st, idx}
        {@const current = idx === snap.index}
        {@const vote = bgStore.feedbackMap[st.track.key]}
        <li class="track-row" class:current>
          <button
            type="button"
            class="track-main"
            onclick={() => {
              if (useSpotifyDefault) embedScope = 'track';
              void previewPlayer.selectTrack(idx, !useSpotifyDefault);
            }}
          >
            <span class="mono idx">
              {#if current && snap.playing}
                <span class="eq-bars" aria-hidden="true"><span></span><span></span><span></span><span></span></span>
              {:else}
                {String(idx + 1).padStart(2, '0')}
              {/if}
            </span>
            <div class="t-info">
              <div class="t-title">{st.track.title}</div>
              <div class="t-sub">{st.track.artist} · <span class="why-inline">{st.why}</span></div>
            </div>
          </button>
          <div class="t-actions">
            <button
              type="button"
              class="vote-btn"
              class:loved={vote === 'loved'}
              title="Love track"
              onclick={() => handleVote(st.track.key, 'loved')}
            >
              ♥
            </button>
            <button
              type="button"
              class="vote-btn"
              class:skipped={vote === 'skipped'}
              title="Skip track"
              onclick={() => handleVote(st.track.key, 'skipped')}
            >
              ✕
            </button>
          </div>
        </li>
      {/each}
    </ol>
  {/if}
</section>

{#if postcardOpen}
  <div class="modal-backdrop" role="dialog" aria-modal="true" aria-label="Barograph Postcard">
    <div class="panel modal-card">
      <div class="modal-head">
        <span class="mono tag">BAROGRAPH POSTCARD (1200×630 SVG)</span>
        <button type="button" class="btn-hw" onclick={() => (postcardOpen = false)}>Close</button>
      </div>
      {#if postcardBusy}
        <div class="empty-state mono">RENDERING SVG POSTCARD...</div>
      {:else if postcardSvg}
        <div class="svg-preview">{@html postcardSvg}</div>
      {:else}
        <div class="empty-state mono">Could not generate postcard SVG.</div>
      {/if}
      <div class="modal-foot">
        {#if postcardSvg}
          <button type="button" class="btn-hw btn-primary" onclick={downloadSvg}>Download SVG</button>
        {/if}
        <button type="button" class="btn-hw" disabled={shareBusy} onclick={copyShareUrl}>
          {shareBusy ? 'Publishing...' : 'Copy Share Link'}
        </button>
        {#if copyNotice}<span class="mono copy-note">{copyNotice}</span>{/if}
      </div>
    </div>
  </div>
{/if}

<style>
  .deck-card {
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .deck-header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 12px;
  }
  .title-block {
    flex: 1 1 320px;
  }
  .tag {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--accent-sky);
  }
  h2 {
    margin: 4px 0 6px;
    font-size: 19px;
    line-height: 1.25;
  }
  .rationale-body {
    margin: 0;
    font-size: 13.5px;
    color: var(--ink-secondary);
  }
  .deck-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: flex-start;
  }
  .now-playing {
    display: grid;
    grid-template-columns: 64px 1fr auto;
    gap: 14px;
    align-items: center;
    padding: 12px;
    border-radius: var(--radius-module);
    background: var(--bg-sunken);
    border: 1px solid var(--border-hairline);
  }
  @media (max-width: 600px) {
    .now-playing {
      grid-template-columns: 52px 1fr;
    }
    .transport {
      grid-column: 1 / -1;
      justify-content: flex-end;
    }
  }
  .art-box {
    width: 64px;
    height: 64px;
    border-radius: 8px;
    background: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .art-box img {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .art-fallback {
    font-size: 22px;
    color: var(--accent-sky);
  }
  .np-meta {
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 3px;
  }
  .np-title-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .sonic-dna-strip {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 10px 12px;
    border-radius: var(--radius-module);
    background: var(--bg-sunken);
    border: 1px solid var(--border-hairline);
  }
  .dna-title {
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.1em;
    color: var(--ink-muted);
  }
  .dna-meters {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 10px;
  }
  @media (max-width: 640px) {
    .dna-meters {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
  .dna-item {
    display: flex;
    flex-direction: column;
    gap: 3px;
  }
  .dna-lbl {
    font-size: 9.5px;
    color: var(--ink-secondary);
  }
  .dna-track {
    height: 5px;
    border-radius: 99px;
    background: var(--bg-surface);
    overflow: hidden;
  }
  .dna-fill {
    height: 100%;
    border-radius: 99px;
    transition: width 240ms cubic-bezier(0.22, 1, 0.36, 1);
  }
  .dna-val {
    font-size: 10px;
    color: var(--ink-muted);
  }
  .np-title {
    font-size: 15px;
    font-weight: 700;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .np-artist {
    font-size: 13px;
    color: var(--ink-secondary);
  }
  .np-why {
    font-size: 12px;
    color: var(--accent-gold);
  }
  .progress-bar {
    height: 4px;
    border-radius: 99px;
    background: var(--bg-surface);
    overflow: hidden;
    margin-top: 4px;
  }
  .progress-fill {
    height: 100%;
    background: var(--accent-orange);
    transition: width 150ms linear;
  }
  .np-sub {
    font-size: 11px;
    color: var(--ink-muted);
    display: flex;
    gap: 10px;
  }
  .err {
    color: var(--accent-rose);
  }
  .transport {
    display: flex;
    gap: 6px;
  }
  .t-btn {
    min-width: 40px;
    padding: 0 10px;
  }
  .player-mode-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    justify-content: space-between;
  }
  .mode-pills {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }
  .mode-btn {
    padding: 4px 10px;
    border-radius: var(--radius-pill);
    border: 1px solid var(--border-hairline);
    background: var(--bg-sunken);
    color: var(--ink-secondary);
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
  }
  .mode-btn.active {
    border-color: var(--accent-green);
    background: var(--accent-green-soft);
    color: var(--ink-primary);
  }
  .mode-fallback-badge {
    font-size: 10.5px;
    padding: 3px 9px;
    border-radius: var(--radius-pill);
    background: var(--bg-sunken);
    color: var(--ink-secondary);
    border: 1px solid var(--border-hairline);
  }
  .vote-toast {
    padding: 8px 12px;
    border-radius: 8px;
    background: var(--accent-green-soft);
    border: 1px solid var(--accent-green);
    color: var(--ink-primary);
    font-size: 11.5px;
  }
  .chip-link {
    font-size: 11.5px;
    color: var(--accent-sky);
    background: none;
    border: none;
    padding: 0;
    cursor: pointer;
    text-decoration: none;
  }
  .track-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .track-row {
    display: flex;
    align-items: center;
    gap: 8px;
    border-radius: 8px;
    border: 1px solid transparent;
    padding: 4px 8px;
  }
  .track-row:hover {
    background: var(--bg-surface);
  }
  .track-row.current {
    background: var(--accent-sky-soft);
    border-color: var(--accent-sky);
  }
  .track-main {
    flex: 1;
    min-width: 0;
    background: none;
    border: none;
    color: inherit;
    text-align: left;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 4px 0;
    cursor: pointer;
  }
  .idx {
    font-size: 12px;
    color: var(--ink-muted);
    width: 22px;
    flex-shrink: 0;
  }
  .t-info {
    min-width: 0;
  }
  .t-title {
    font-size: 13.5px;
    font-weight: 600;
  }
  .t-sub {
    font-size: 12px;
    color: var(--ink-secondary);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .why-inline {
    color: var(--ink-muted);
  }
  .t-actions {
    display: flex;
    gap: 4px;
    flex-shrink: 0;
  }
  .vote-btn {
    width: 32px;
    height: 32px;
    border-radius: 6px;
    border: 1px solid var(--border-hairline);
    background: var(--bg-surface);
    color: var(--ink-muted);
    cursor: pointer;
  }
  .vote-btn.loved {
    border-color: var(--accent-green);
    color: var(--accent-green);
    background: var(--accent-green-soft);
  }
  .vote-btn.skipped {
    border-color: var(--accent-rose);
    color: var(--accent-rose);
    background: var(--accent-rose-soft);
  }
  .empty-state {
    padding: 28px;
    text-align: center;
    color: var(--ink-secondary);
    font-size: 12.5px;
  }
  .deck-skeleton {
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding: 18px 20px;
  }
  .deck-skel-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    color: var(--ink-secondary);
  }
  .deck-skel-pill {
    font-size: 10px;
    padding: 2px 8px;
    border-radius: 5px;
    background: var(--accent-teal-soft, rgba(0, 212, 170, 0.14));
    color: var(--accent-teal, #00d4aa);
  }
  .deck-skel-bar {
    height: 12px;
    border-radius: 999px;
    background: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    animation: deckSkelPulse 1.6s ease-in-out infinite;
  }
  .deck-skel-bar.lg {
    height: 22px;
    width: 58%;
  }
  .deck-skel-bar.md {
    width: 82%;
  }
  .deck-skel-bar.short {
    width: 46%;
  }
  @keyframes deckSkelPulse {
    0%, 100% { opacity: 0.48; }
    50% { opacity: 0.92; }
  }
  @media (prefers-reduced-motion: reduce) {
    .deck-skel-bar {
      animation: none !important;
    }
  }
  .modal-backdrop {
    position: fixed;
    inset: 0;
    z-index: 60;
    background: rgba(2, 6, 23, 0.72);
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 16px;
  }
  .modal-card {
    width: min(760px, 100%);
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .modal-head,
  .modal-foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }
  .modal-foot {
    justify-content: flex-start;
  }
  .svg-preview :global(svg) {
    width: 100%;
    height: auto;
    border-radius: 8px;
    border: 1px solid var(--border-hairline);
  }
  .copy-note {
    font-size: 12px;
    color: var(--accent-green);
  }
</style>
