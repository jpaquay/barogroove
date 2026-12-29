<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import AdvisorBar from './components/advisor/AdvisorBar.svelte';
  import BarometerDial from './components/stage/BarometerDial.svelte';
  import GeocacheRoulette from './components/stage/GeocacheRoulette.svelte';
  import SetlistDeck from './components/stage/SetlistDeck.svelte';
  import SkyCanvas from './components/stage/SkyCanvas.svelte';
  import ThemeCorridorPad from './components/stage/ThemeCorridorPad.svelte';
  import { bgStore } from './lib/stores.svelte';

  let privacyDialog: HTMLDialogElement | null = $state(null);
  let privacyTrigger: HTMLElement | null = null;
  let liveAnnouncement = $state('');
  let showBackToTop = $state(false);
  let prevGeocacheId: string | null = null;
  let prevPlaylistId: string | null = null;
  let prevScenario: string | null = null;

  function openPrivacyDialog(): void {
    if (!privacyDialog) return;
    privacyTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (typeof privacyDialog.showModal === 'function') {
      if (!privacyDialog.open) privacyDialog.showModal();
    } else {
      privacyDialog.setAttribute('open', '');
    }
  }

  function closePrivacyDialog(): void {
    if (!privacyDialog) return;
    if (typeof privacyDialog.close === 'function') {
      if (privacyDialog.open) privacyDialog.close();
    } else {
      privacyDialog.removeAttribute('open');
    }
    privacyTrigger?.focus();
    privacyTrigger = null;
  }

  function onPrivacyBackdropClick(e: MouseEvent): void {
    if (e.target === privacyDialog) {
      closePrivacyDialog();
    }
  }

  function openSettings(): void {
    (bgStore as { ensureAuthSubscribed?: () => void }).ensureAuthSubscribed?.();
    bgStore.settingsOpen = true;
  }

  function scrollToTop(): void {
    if (typeof window === 'undefined') return;
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    window.scrollTo({ top: 0, behavior: reduced ? 'auto' : 'smooth' });
    document.querySelector<HTMLElement>('.topbar .nav-pill')?.focus({ preventScroll: true });
  }

  $effect(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.lang = bgStore.locale;
    }
  });

  $effect(() => {
    if (typeof document === 'undefined') return;
    if (bgStore.view === 'almanac') {
      document.title = `BAROGROOVE — ${bgStore.t.almanacTab}`;
    } else if (bgStore.view === 'ops') {
      document.title = 'BAROGROOVE — AI Telemetry Inspector';
    } else {
      document.title = 'BAROGROOVE — your sky has a soundtrack';
    }
  });

  $effect(() => {
    const gc = bgStore.geocache;
    const pl = bgStore.playlist;
    const scenario = bgStore.activeScenario;
    untrack(() => {
      if (gc?.id && prevGeocacheId !== null && gc.id !== prevGeocacheId) {
        liveAnnouncement = `Location updated to ${gc.city}, ${gc.name}.`;
      }
      if (gc?.id) prevGeocacheId = gc.id;

      if (pl?.id && prevPlaylistId !== null && pl.id !== prevPlaylistId) {
        liveAnnouncement = `Setlist updated: ${pl.title}, ${pl.tracks.length} tracks.`;
      }
      if (pl?.id) prevPlaylistId = pl.id;

      if (scenario && scenario !== prevScenario) {
        liveAnnouncement = `Barometer scenario active: ${scenario.replaceAll('_', ' ')}.`;
      }
      prevScenario = scenario;
    });
  });

  onMount(() => {
    bgStore.init();
    if (typeof window === 'undefined') return;
    const onScroll = () => {
      showBackToTop = window.scrollY > 420;
    };
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  });
</script>

<a href="#main-content" class="skip-link">{bgStore.t.skipToMain}</a>

<div class="sr-only" role="status" aria-live="polite" aria-atomic="true">
  {liveAnnouncement}
</div>

<SkyCanvas sky={bgStore.skySliders} themeId={bgStore.selectedThemeId} palette={bgStore.themePref} />

<div class="studio-shell">
  <header class="topbar panel">
    <div class="brand">
      <div class="brand-title-row">
        <h1 class="mono wordmark">BAROGROOVE</h1>
        <span class="mono version">v2 STUDIO</span>
        {#if showBackToTop}
          <button
            type="button"
            class="btn-hw mono topbar-top-btn"
            aria-label={bgStore.t.backToTop}
            title={bgStore.t.backToTop}
            onclick={scrollToTop}
          >
            <span aria-hidden="true">↑</span>
          </button>
        {/if}
      </div>
      <p class="brand-purpose">Barometric pressure &amp; local sky telemetry turned into weather-driven setlists.</p>
    </div>

    <nav class="nav-tabs" aria-label={bgStore.t.primaryNavLabel}>
      <button
        type="button"
        class="nav-pill mono"
        class:active={bgStore.view === 'stage'}
        aria-current={bgStore.view === 'stage' ? 'page' : undefined}
        onclick={() => bgStore.navigate('stage')}
      >
        {bgStore.t.stageTab}
      </button>
      <button
        type="button"
        class="nav-pill mono"
        class:active={bgStore.view === 'almanac'}
        aria-current={bgStore.view === 'almanac' ? 'page' : undefined}
        onclick={() => bgStore.navigate('almanac')}
      >
        {bgStore.t.almanacTab}
      </button>
    </nav>

    <div class="top-actions">
      <button
        type="button"
        class="btn-hw mono discover-btn"
        aria-haspopup="dialog"
        aria-expanded={bgStore.discoverOpen}
        onclick={() => (bgStore.discoverOpen = true)}
      >
        <span aria-hidden="true">🎙</span>
        <span>{bgStore.t.discoverBtn}</span>
      </button>
      <button
        type="button"
        class="btn-hw mono palette-toggle"
        title="Cycle studio palette (Daylight · Helium · Volt · Cyber)"
        aria-label={bgStore.t.paletteToggleLabel}
        onclick={() => bgStore.cyclePalette()}
      >
        <span class="swatch-dot" aria-hidden="true"></span>
        <span>{bgStore.activePaletteLabel().toUpperCase()}</span>
      </button>
      <button
        type="button"
        class="btn-hw mono audio-toggle"
        class:active={bgStore.skyAudioEnabled}
        aria-pressed={bgStore.skyAudioEnabled}
        onclick={() => bgStore.toggleSkyAudio()}
      >
        <span
          class="led"
          aria-hidden="true"
          style:color={bgStore.skyAudioEnabled ? 'var(--accent-orange)' : 'var(--ink-muted)'}
        ></span>
        <span>{bgStore.skyAudioEnabled ? bgStore.t.skyAudioOn : bgStore.t.skyAudioOff}</span>
      </button>
      <button
        type="button"
        class="btn-hw mono ask-ai-btn"
        aria-haspopup="dialog"
        aria-expanded={bgStore.advisorOpen}
        aria-controls="advisor-dialog"
        title={bgStore.t.askAdvisor}
        onclick={() => (bgStore.advisorOpen = true)}
      >
        <span class="led" aria-hidden="true"></span>
        <span>{bgStore.t.askAiShort}</span>
      </button>
      <button
        type="button"
        class="btn-hw mono"
        aria-haspopup="dialog"
        aria-expanded={bgStore.settingsOpen}
        title={bgStore.spotifyNeedsRepair ? 'Spotify permissions need re-pairing' : undefined}
        onclick={openSettings}
      >
        {#if bgStore.spotifyNeedsRepair}
          <span class="led repair-led" aria-hidden="true"></span>
        {/if}
        <span>{bgStore.t.settingsBtn}</span>
      </button>
    </div>
  </header>

  <main id="main-content" tabindex="-1" class="studio-main">
    {#if bgStore.errorBanner}
      <div class="panel error-banner" role="alert">
        <span>{bgStore.errorBanner}</span>
        <button type="button" class="btn-hw" onclick={() => (bgStore.errorBanner = null)}>
          {bgStore.t.dismissBtn}
        </button>
      </div>
    {/if}

    {#if !bgStore.auth.uid}
      <div class="zero-cred-note mono">{bgStore.t.signInBanner}</div>
    {/if}

    {#if bgStore.view === 'stage'}
      <nav class="stage-jump-bar panel" aria-label={bgStore.t.jumpNavLabel}>
        <a class="jump-link mono" href="#section-sky">{bgStore.t.jumpSky}</a>
        <a class="jump-link mono" href="#section-theme">{bgStore.t.jumpTheme}</a>
        <a class="jump-link mono" href="#section-setlist">
          <span>{bgStore.t.jumpSetlist}{#if bgStore.playlist?.tracks?.length}&nbsp;({bgStore.playlist.tracks.length}){/if}</span>
        </a>
        {#if showBackToTop}
          <button
            type="button"
            class="jump-link jump-top mono"
            aria-label={bgStore.t.backToTop}
            title={bgStore.t.backToTop}
            onclick={scrollToTop}
          >
            <span aria-hidden="true">↑</span>
          </button>
        {/if}
      </nav>
      <div class="stage-grid">
        <div class="left-rack">
          <GeocacheRoulette />
          <BarometerDial />
          <ThemeCorridorPad />
        </div>
        <div class="right-rack">
          <SetlistDeck />
        </div>
      </div>
    {:else if bgStore.view === 'almanac'}
      {#await import('./views/AlmanacView.svelte')}
        <div class="panel lazy-loading mono" role="status" aria-live="polite">
          LOADING ALMANAC & QNA...
        </div>
      {:then Mod}
        <Mod.default />
      {/await}
    {:else if bgStore.view === 'ops'}
      {#await import('./views/OpsTelemetryView.svelte')}
        <div class="panel lazy-loading mono" role="status" aria-live="polite">
          LOADING OPS TELEMETRY...
        </div>
      {:then Mod}
        <Mod.default />
      {/await}
    {/if}
  </main>

  <AdvisorBar />

  <footer class="studio-footer">
    <a href="https://github.com/jpaquay/barogroove" target="_blank" rel="noopener noreferrer">GitHub</a>
    <span aria-hidden="true" class="footer-sep">·</span>
    <span>
      Made with <span aria-hidden="true">❤️</span> by
      <a href="https://web3.netdev.be/" target="_blank" rel="noopener noreferrer">web3.netdev.be</a>
    </span>
    <span aria-hidden="true" class="footer-sep">·</span>
    <button type="button" class="footer-btn" onclick={openPrivacyDialog}>
      {bgStore.t.privacyBtn}
    </button>
    <span aria-hidden="true" class="footer-sep">·</span>
    <button type="button" class="footer-btn" data-nd-consent="1">
      {bgStore.t.cookiesBtn}
    </button>
  </footer>
</div>

<dialog
  bind:this={privacyDialog}
  class="privacy-dialog panel"
  aria-labelledby="privacy-dialog-title"
  oncancel={(e) => {
    e.preventDefault();
    closePrivacyDialog();
  }}
  onclick={onPrivacyBackdropClick}
>
  <div class="privacy-dialog-head">
    <h2 id="privacy-dialog-title" class="mono">BAROGROOVE PRIVACY</h2>
    <button
      type="button"
      class="btn-hw"
      aria-label="Close privacy dialog"
      onclick={closePrivacyDialog}
    >
      {bgStore.t.closeBtn}
    </button>
  </div>
  <div class="privacy-dialog-body">
    <p>
      <strong>Zero-Credential Stage:</strong> BAROGROOVE works without signing in. Your selected
      locale, studio palette, and offline-saved decks are kept only in your browser&apos;s local storage.
    </p>
    <p>
      <strong>Firebase Auth (Google Sign-In):</strong> Optional sign-in via Google authenticates
      your Almanac, feedback votes, and Cloud Run API requests.
    </p>
    <p>
      <strong>Optional Spotify &amp; Last.fm OAuth:</strong> If you pair Spotify or Last.fm under
      SETUP, encrypted OAuth/session credentials are used solely to sync listening history and export setlists.
    </p>
    <p>
      <strong>Optional GA4 Analytics:</strong> Privacy-first telemetry via <code>nd-analytics.js</code>
      runs with zero ads and zero cross-site tracking; manage or opt out anytime via <strong>Cookies</strong>.
    </p>
  </div>
</dialog>

{#if bgStore.discoverOpen}
  {#await import('./components/stage/DiscoverModal.svelte') then Mod}
    <Mod.default />
  {/await}
{/if}

{#if bgStore.settingsOpen}
  {#await import('./views/SettingsDrawer.svelte') then Mod}
    <Mod.default />
  {/await}
{/if}

<style>
  .studio-shell {
    position: relative;
    z-index: 1;
    max-width: 1260px;
    margin: 0 auto;
    padding: 14px 16px 28px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .topbar {
    padding: 10px 14px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }
  .topbar-top-btn {
    display: none;
  }
  @media (min-width: 961px) {
    .topbar {
      position: sticky;
      top: 0;
      z-index: 40;
      background: var(--bg-elevated);
    }
    .topbar-top-btn {
      display: inline-flex;
      min-height: 28px;
      min-width: 30px;
      padding: 0 8px;
      font-size: 11px;
    }
  }
  @media (max-width: 640px) {
    .topbar {
      padding: 8px 10px;
      gap: 8px;
    }
    .brand-purpose {
      display: none;
    }
  }
  .brand {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .brand-title-row {
    display: flex;
    align-items: baseline;
    gap: 8px;
  }
  .wordmark {
    margin: 0;
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.14em;
    line-height: 1.2;
  }
  .brand-purpose {
    margin: 0;
    font-size: 11px;
    color: var(--ink-secondary);
    line-height: 1.3;
  }
  .version {
    font-size: 10.5px;
    color: var(--accent-orange);
    font-weight: 700;
  }
  .nav-tabs {
    display: inline-flex;
    background: var(--bg-sunken);
    padding: 3px;
    border-radius: 10px;
    border: 1px solid var(--border-input);
    gap: 4px;
  }
  .nav-pill {
    min-height: 34px;
    padding: 6px 14px;
    border: none;
    border-radius: 7px;
    background: transparent;
    color: var(--ink-secondary);
    font-size: 12px;
    font-weight: 700;
    cursor: pointer;
  }
  .nav-pill.active {
    background: var(--bg-elevated);
    color: var(--ink-primary);
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.25);
  }
  .top-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .swatch-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: linear-gradient(135deg, var(--accent-primary), var(--accent-secondary));
    box-shadow: 0 0 8px var(--accent-primary);
    flex-shrink: 0;
  }
  .palette-toggle,
  .discover-btn {
    font-size: 11px;
    padding: 0 11px;
  }
  .discover-btn {
    border-color: var(--accent-secondary);
    color: var(--accent-secondary);
  }
  .audio-toggle.active {
    border-color: var(--accent-orange);
    color: var(--accent-orange);
  }
  .repair-led {
    background: var(--accent-gold);
    color: var(--accent-gold);
  }
  .studio-main {
    outline: none;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .error-banner {
    padding: 10px 14px;
    border-color: var(--accent-rose);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    font-size: 13px;
  }
  .zero-cred-note {
    font-size: 11px;
    color: var(--ink-secondary);
    padding: 0 4px;
  }
  .stage-jump-bar {
    display: none;
  }
  @media (max-width: 960px) {
    .stage-jump-bar {
      display: flex;
      position: sticky;
      top: 0;
      z-index: 40;
      background: var(--bg-elevated);
      padding: 5px 6px;
      gap: 5px;
      justify-content: space-between;
      overflow-x: auto;
      scrollbar-width: none;
    }
  }
  .jump-link {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex: 1 1 auto;
    min-width: 0;
    min-height: 36px;
    padding: 4px 8px;
    border-radius: 8px;
    background: var(--bg-surface);
    border: 1px solid var(--border-input);
    color: var(--ink-primary);
    font-size: 11px;
    font-weight: 700;
    text-decoration: none;
    white-space: nowrap;
  }
  .jump-link:hover {
    border-color: var(--accent-primary);
    background: var(--bg-elevated);
  }
  .jump-top {
    flex: 0 0 auto;
    min-width: 36px;
    padding: 4px 8px;
    cursor: pointer;
  }
  .stage-grid {
    display: grid;
    grid-template-columns: minmax(min(340px, 100%), 520px) minmax(0, 1fr);
    gap: 14px;
    align-items: start;
  }
  @media (max-width: 960px) {
    .stage-grid {
      grid-template-columns: 1fr;
    }
  }
  .left-rack,
  .right-rack {
    display: flex;
    flex-direction: column;
    gap: 14px;
    min-width: 0;
  }
  .lazy-loading {
    padding: 28px;
    text-align: center;
    font-size: 12px;
    color: var(--ink-secondary);
  }
  .studio-footer {
    margin-top: 8px;
    padding: 10px 4px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: 6px 10px;
    text-align: center;
    font-size: 12px;
    color: var(--ink-muted);
  }
  .studio-footer a,
  .studio-footer .footer-btn {
    display: inline-flex;
    align-items: center;
    min-height: 28px;
    padding: 2px 6px;
    border-radius: 6px;
    color: var(--accent-sky);
    text-decoration: none;
    background: none;
    border: none;
    font: inherit;
    cursor: pointer;
  }
  .studio-footer a:hover,
  .studio-footer .footer-btn:hover {
    text-decoration: underline;
  }
  .footer-sep {
    opacity: 0.45;
  }
  .privacy-dialog {
    max-width: 520px;
    width: calc(100% - 2rem);
    max-height: calc(100dvh - 2rem);
    overflow-y: auto;
    overscroll-behavior: contain;
    margin: auto;
    padding: 20px;
    color: var(--ink-primary);
    background: var(--bg-elevated);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-chassis);
  }
  .privacy-dialog::backdrop {
    background: rgba(2, 6, 23, 0.72);
    backdrop-filter: blur(4px);
  }
  .privacy-dialog-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--border-hairline);
  }
  .privacy-dialog-head h2 {
    margin: 0;
    font-size: 14px;
    letter-spacing: 0.08em;
  }
  .privacy-dialog-body {
    margin-top: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    font-size: 12.5px;
    line-height: 1.5;
    color: var(--ink-secondary);
  }
  .privacy-dialog-body p {
    margin: 0;
  }
  .privacy-dialog-body strong {
    color: var(--ink-primary);
  }
</style>
