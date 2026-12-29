<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api } from '../../lib/api';
  import { previewPlayer, type PlayerSnapshot } from '../../lib/audio/player';
  import { bgStore } from '../../lib/stores.svelte';
  import {
    sanitizeArtworkUrl,
    sanitizeExternalUrl,
    sanitizeSpotifyEmbedUrl,
  } from '../../lib/urlSafety';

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
  let postcardBlobUrl = $state<string | null>(null);
  let postcardDialog: HTMLDialogElement | undefined = $state();
  let postcardCloseBtn: HTMLButtonElement | undefined = $state();
  let postcardTrigger: HTMLElement | null = null;
  let postcardOpen = $state(false);
  let postcardBusy = $state(false);
  let playerPreference = $state<'auto' | 'spotify' | 'sample'>('auto');
  let embedScope = $state<'playlist' | 'track'>('playlist');
  let copyNotice = $state<string | null>(null);
  let shareBusy = $state(false);
  let voteToast = $state<string | null>(null);
  let voteToastTimer: ReturnType<typeof setTimeout> | null = null;

  function revokePostcardUrl() {
    if (postcardBlobUrl) {
      try {
        URL.revokeObjectURL(postcardBlobUrl);
      } catch {
        // ignore in non-browser/jsdom environments
      }
      postcardBlobUrl = null;
    }
  }

  const unsub = previewPlayer.subscribe((next) => {
    snap = next;
  });

  onDestroy(() => {
    unsub();
    revokePostcardUrl();
    if (voteToastTimer) clearTimeout(voteToastTimer);
  });

  onMount(() => {
    const onKey = (ev: KeyboardEvent) => {
      const target = ev.target as HTMLElement | null;
      if (
        target &&
        target.closest(
          'input, textarea, select, button, a, summary, [role="slider"], [role="button"], [contenteditable="true"]'
        )
      ) {
        return;
      }
      if (bgStore.discoverOpen || bgStore.settingsOpen || postcardOpen || bgStore.advisorOpen) {
        return;
      }
      const noMods = !ev.shiftKey && !ev.ctrlKey && !ev.metaKey && !ev.altKey;
      if (ev.code === 'Space' && noMods) {
        // Only toggle deck playback when focus lives inside the Setlist Deck; never hijack page Spacebar scrolling.
        if (target?.closest('#section-setlist') || document.activeElement?.closest('#section-setlist')) {
          ev.preventDefault();
          void previewPlayer.togglePlay();
        }
      } else if ((ev.code === 'KeyK' || ev.code === 'KeyP') && noMods) {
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
    const plUrl = sanitizeExternalUrl(bgStore.playlist?.sink?.external_url, ['open.spotify.com']);
    if (plUrl && plUrl.includes('open.spotify.com/playlist/')) {
      const id = plUrl.split('open.spotify.com/playlist/')[1]?.split('?')[0];
      if (id && /^[A-Za-z0-9]+$/.test(id)) {
        return sanitizeSpotifyEmbedUrl(
          `https://open.spotify.com/embed/playlist/${id}${isLightTheme ? '' : '?theme=0'}`
        );
      }
    }
    return null;
  });

  const trackEmbedUrl = $derived.by(() => {
    const uri = activeTrack?.track.spotify_uri || snap.spotifyUri;
    if (uri?.startsWith('spotify:track:')) {
      const id = uri.slice('spotify:track:'.length);
      if (/^[A-Za-z0-9]+$/.test(id)) {
        return sanitizeSpotifyEmbedUrl(
          `https://open.spotify.com/embed/track/${id}${isLightTheme ? '' : '?theme=0'}`
        );
      }
    }
    if (snap.spotifyEmbedUrl) {
      const base = sanitizeSpotifyEmbedUrl(snap.spotifyEmbedUrl);
      if (!base) return null;
      return isLightTheme ? base : `${base}${base.includes('?') ? '&' : '?'}theme=0`;
    }
    return null;
  });

  const safeSpotifyExternalUrl = $derived(
    sanitizeExternalUrl(bgStore.playlist?.sink?.external_url, ['open.spotify.com'])
  );

  const safeArtworkUrl = $derived(sanitizeArtworkUrl(snap.artworkUrl));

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

  function closePostcard() {
    if (postcardDialog) {
      if (typeof postcardDialog.close === 'function' && postcardDialog.open) {
        postcardDialog.close();
      } else {
        postcardDialog.removeAttribute('open');
      }
    }
    postcardOpen = false;
    postcardTrigger?.focus();
    postcardTrigger = null;
  }

  function onPostcardKeyDown(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      closePostcard();
      return;
    }
    if (e.key !== 'Tab' || !postcardDialog) return;
    const focusables = Array.from(
      postcardDialog.querySelectorAll<HTMLElement>(
        'a[href], button:not(:disabled), [tabindex]:not([tabindex="-1"])'
      )
    );
    if (focusables.length === 0) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  $effect(() => {
    if (postcardOpen && postcardDialog) {
      if (typeof postcardDialog.showModal === 'function') {
        if (!postcardDialog.open) postcardDialog.showModal();
      } else {
        postcardDialog.setAttribute('open', '');
      }
      postcardCloseBtn?.focus();
    }
  });

  async function openPostcard() {
    if (!bgStore.playlist) return;
    postcardTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    postcardOpen = true;
    postcardBusy = true;
    revokePostcardUrl();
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
      if (postcardSvg && typeof URL.createObjectURL === 'function') {
        postcardBlobUrl = URL.createObjectURL(
          new Blob([postcardSvg], { type: 'image/svg+xml;charset=utf-8' })
        );
      }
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

<section id="section-setlist" class="panel deck-card" aria-label={bgStore.t.deckSectionLabel}>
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
        <span class="mono tag" style:color="var(--theme-ink, var(--theme-accent))">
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
            aria-pressed={useSpotifyDefault}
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
            aria-pressed={!useSpotifyDefault}
            onclick={() => (playerPreference = 'sample')}
          >
            30s Sample
          </button>
          {#if useSpotifyDefault && playlistEmbedUrl && trackEmbedUrl}
            <button
              type="button"
              class="mode-btn mono"
              aria-pressed={embedScope === 'track'}
              onclick={() => (embedScope = embedScope === 'playlist' ? 'track' : 'playlist')}
            >
              {embedScope === 'playlist' ? 'Switch to Active Track' : 'Switch to Full Playlist'}
            </button>
          {/if}
        {:else}
          <span class="mono mode-fallback-badge">30s Sample Fallback</span>
        {/if}
      </div>
      {#if safeSpotifyExternalUrl}
        <a
          class="chip-link mono"
          href={safeSpotifyExternalUrl}
          target="_blank"
          rel="noopener noreferrer"
        >
          Open in Spotify ↗
        </a>
      {/if}
    </div>

    <div class="player-slot">
      {#if useSpotifyDefault && activeSpotifyEmbedUrl}
        <iframe
          title="Spotify Player"
          src={activeSpotifyEmbedUrl}
          width="100%"
          height={embedScope === 'playlist' && playlistEmbedUrl ? 352 : 152}
          frameborder="0"
          referrerpolicy="no-referrer"
          sandbox="allow-scripts allow-same-origin allow-popups allow-forms"
          allow="autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture"
          loading="lazy"
          style="border-radius: 10px;"
        ></iframe>
      {:else if activeTrack}
        <div class="now-playing">
          <div class="art-box">
            {#if safeArtworkUrl}
              <img
                src={safeArtworkUrl}
                alt={`${activeTrack.track.title} artwork`}
                width="64"
                height="64"
                loading="lazy"
                decoding="async"
              />
            {:else}
              <span class="mono art-fallback" aria-hidden="true">♪</span>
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
            <button type="button" class="btn-hw t-btn" aria-label={bgStore.t.prevTrack} onclick={() => previewPlayer.prev()}>
              ⏮
            </button>
            <button
              type="button"
              class="btn-hw btn-primary t-btn"
              aria-label={snap.playing ? bgStore.t.pausePreview : bgStore.t.playPreview}
              aria-pressed={snap.playing}
              onclick={() => previewPlayer.togglePlay()}
            >
              {snap.playing ? '⏸' : '▶'}
            </button>
            <button type="button" class="btn-hw t-btn" aria-label={bgStore.t.nextTrack} onclick={() => previewPlayer.next()}>
              ⏭
            </button>
          </div>
        </div>
      {/if}
    </div>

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
              title={bgStore.t.loveTrack}
              aria-label={`${bgStore.t.loveTrack}: ${st.track.title}`}
              aria-pressed={vote === 'loved'}
              onclick={() => handleVote(st.track.key, 'loved')}
            >
              <span aria-hidden="true">♥</span>
            </button>
            <button
              type="button"
              class="vote-btn"
              class:skipped={vote === 'skipped'}
              title={bgStore.t.skipTrack}
              aria-label={`${bgStore.t.skipTrack}: ${st.track.title}`}
              aria-pressed={vote === 'skipped'}
              onclick={() => handleVote(st.track.key, 'skipped')}
            >
              <span aria-hidden="true">✕</span>
            </button>
          </div>
        </li>
      {/each}
    </ol>
  {/if}
</section>

{#if postcardOpen}
  <dialog
    bind:this={postcardDialog}
    class="modal-dialog panel"
    aria-labelledby="postcard-modal-title"
    oncancel={(e) => {
      e.preventDefault();
      closePostcard();
    }}
    onclick={(e) => {
      if (e.target === postcardDialog) closePostcard();
    }}
    onkeydown={onPostcardKeyDown}
  >
    <div class="modal-card">
      <div class="modal-head">
        <h2 id="postcard-modal-title" class="mono tag modal-title">{bgStore.t.postcardTitle}</h2>
        <button
          bind:this={postcardCloseBtn}
          type="button"
          class="btn-hw"
          aria-label="Close barograph postcard"
          onclick={closePostcard}
        >
          {bgStore.t.closeBtn}
        </button>
      </div>
      {#if postcardBusy}
        <div class="empty-state mono" role="status" aria-live="polite">RENDERING SVG POSTCARD...</div>
      {:else if postcardBlobUrl}
        <div class="svg-preview">
          <img
            src={postcardBlobUrl}
            alt={`Barograph postcard for ${bgStore.playlist?.title || 'current setlist'}`}
            class="svg-preview-img"
          />
        </div>
      {:else if postcardSvg}
        <div class="empty-state mono">SVG rendered and ready to download.</div>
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
        {#if copyNotice}<span class="mono copy-note" role="status" aria-live="polite">{copyNotice}</span>{/if}
      </div>
    </div>
  </dialog>
{/if}

<style>
  .deck-card {
    scroll-margin-top: 96px;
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
  .player-slot {
    min-height: 122px;
  }
  .now-playing {
    display: grid;
    grid-template-columns: 64px 1fr auto;
    gap: 14px;
    align-items: center;
    min-height: 122px;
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
    min-height: 28px;
    padding: 4px 10px;
    border-radius: var(--radius-pill);
    border: 1px solid var(--border-input);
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
    width: 34px;
    height: 34px;
    border-radius: 6px;
    border: 1px solid var(--border-input);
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
    background: var(--accent-sky-soft);
    color: var(--accent-sky);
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
  .modal-dialog {
    width: min(760px, calc(100% - 2rem));
    max-height: calc(100dvh - 2rem);
    overflow-y: auto;
    overscroll-behavior: contain;
    margin: auto;
    padding: 0;
    color: var(--ink-primary);
    background: var(--bg-elevated);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-chassis);
  }
  .modal-dialog::backdrop {
    background: rgba(2, 6, 23, 0.72);
    backdrop-filter: blur(4px);
  }
  .modal-card {
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .modal-title {
    margin: 0;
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
  .svg-preview-img {
    display: block;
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
