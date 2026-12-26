<script lang="ts">
  import { onMount } from 'svelte';
  import AdvisorBar from './components/advisor/AdvisorBar.svelte';
  import BarometerDial from './components/stage/BarometerDial.svelte';
  import GeocacheRoulette from './components/stage/GeocacheRoulette.svelte';
  import SetlistDeck from './components/stage/SetlistDeck.svelte';
  import SkyCanvas from './components/stage/SkyCanvas.svelte';
  import ThemeCorridorPad from './components/stage/ThemeCorridorPad.svelte';
  import { bgStore } from './lib/stores.svelte';

  let privacyDialog: HTMLDialogElement | null = $state(null);

  function openPrivacyDialog(): void {
    if (!privacyDialog) return;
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
  }

  function onPrivacyBackdropClick(e: MouseEvent): void {
    if (e.target === privacyDialog) {
      closePrivacyDialog();
    }
  }

  onMount(() => {
    bgStore.init();
  });
</script>

<a href="#main-content" class="skip-link">Skip to main content</a>

<SkyCanvas sky={bgStore.skySliders} themeId={bgStore.selectedThemeId} palette={bgStore.themePref} />

<div class="studio-shell">
  <header class="topbar panel">
    <div class="brand">
      <div class="brand-title-row">
        <h1 class="mono wordmark">BAROGROOVE</h1>
        <span class="mono version">v2 STUDIO</span>
      </div>
      <p class="brand-purpose">Barometric pressure &amp; local sky telemetry turned into weather-driven setlists.</p>
    </div>

    <nav class="nav-tabs" aria-label="Primary views">
      <button
        type="button"
        class="nav-pill mono"
        class:active={bgStore.view === 'stage'}
        onclick={() => bgStore.navigate('stage')}
      >
        {bgStore.t.stageTab}
      </button>
      <button
        type="button"
        class="nav-pill mono"
        class:active={bgStore.view === 'almanac'}
        onclick={() => bgStore.navigate('almanac')}
      >
        {bgStore.t.almanacTab}
      </button>
    </nav>

    <div class="top-actions">
      <button
        type="button"
        class="btn-hw mono discover-btn"
        onclick={() => (bgStore.discoverOpen = true)}
      >
        <span>🎙 DISCOVER</span>
      </button>
      <button
        type="button"
        class="btn-hw mono palette-toggle"
        title="Cycle studio palette (Daylight · Helium · Volt · Cyber)"
        aria-label="Cycle studio palette"
        onclick={() => bgStore.cyclePalette()}
      >
        <span class="swatch-dot"></span>
        <span>{bgStore.activePaletteLabel().toUpperCase()}</span>
      </button>
      <button
        type="button"
        class="btn-hw mono audio-toggle"
        class:active={bgStore.skyAudioEnabled}
        onclick={() => bgStore.toggleSkyAudio()}
      >
        <span class="led" style:color={bgStore.skyAudioEnabled ? 'var(--accent-orange)' : 'var(--ink-muted)'}></span>
        <span>{bgStore.skyAudioEnabled ? bgStore.t.skyAudioOn : bgStore.t.skyAudioOff}</span>
      </button>
      <button
        type="button"
        class="btn-hw mono"
        title={bgStore.spotifyNeedsRepair ? 'Spotify permissions need re-pairing' : undefined}
        onclick={() => (bgStore.settingsOpen = true)}
      >
        {#if bgStore.spotifyNeedsRepair}
          <span class="led repair-led" aria-hidden="true"></span>
        {/if}
        <span>{bgStore.t.settingsBtn}</span>
      </button>
    </div>
  </header>

  {#if bgStore.errorBanner}
    <div class="panel error-banner" role="alert">
      <span>{bgStore.errorBanner}</span>
      <button type="button" class="btn-hw" onclick={() => (bgStore.errorBanner = null)}>Dismiss</button>
    </div>
  {/if}

  {#if !bgStore.auth.uid}
    <div class="zero-cred-note mono">{bgStore.t.signInBanner}</div>
  {/if}

  <main id="main-content" tabindex="-1" class="studio-main">
    {#if bgStore.view === 'stage'}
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
        <div class="panel lazy-loading mono">LOADING ALMANAC & QNA...</div>
      {:then Mod}
        <Mod.default />
      {/await}
    {:else if bgStore.view === 'ops'}
      {#await import('./views/OpsTelemetryView.svelte')}
        <div class="panel lazy-loading mono">LOADING OPS TELEMETRY...</div>
      {:then Mod}
        <Mod.default />
      {/await}
    {/if}
  </main>

  <footer class="studio-footer">
    <a href="https://github.com/jpaquay/barogroove" target="_blank" rel="noopener noreferrer">GitHub</a>
    <span aria-hidden="true" class="footer-sep">·</span>
    <span>Made with ❤️ by <a href="https://web3.netdev.be/" target="_blank" rel="noopener noreferrer">web3.netdev.be</a></span>
    <span aria-hidden="true" class="footer-sep">·</span>
    <button type="button" class="footer-btn" onclick={openPrivacyDialog}>Privacy</button>
    <span aria-hidden="true" class="footer-sep">·</span>
    <button type="button" class="footer-btn" data-nd-consent="1">Cookies</button>
  </footer>
</div>

<dialog
  bind:this={privacyDialog}
  class="privacy-dialog panel"
  aria-labelledby="privacy-dialog-title"
  onclick={onPrivacyBackdropClick}
>
  <div class="privacy-dialog-head">
    <h2 id="privacy-dialog-title" class="mono">BAROGROOVE PRIVACY</h2>
    <button type="button" class="btn-hw" aria-label="Close privacy dialog" onclick={closePrivacyDialog}>
      Close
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

<AdvisorBar />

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
    padding: 14px 16px 84px;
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
    border: 1px solid var(--border-hairline);
    gap: 4px;
  }
  .nav-pill {
    padding: 7px 14px;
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
  .stage-grid {
    display: grid;
    grid-template-columns: minmax(340px, 520px) minmax(0, 1fr);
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
  .studio-main {
    outline: none;
  }
  .studio-footer {
    margin-top: 8px;
    padding: 10px 4px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: 8px 12px;
    text-align: center;
    font-size: 12px;
    color: var(--ink-muted);
  }
  .studio-footer a,
  .studio-footer .footer-btn {
    color: var(--accent-sky);
    text-decoration: none;
    background: none;
    border: none;
    padding: 0;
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
