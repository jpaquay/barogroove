<script lang="ts">
  import { api } from '../lib/api';
  import { signInWithGoogle, signOutGoogle } from '../lib/firebaseAuth';
  import { bgStore, type ThemePreference } from '../lib/stores.svelte';
  import type { LocaleCode } from '../lib/l10n';

  let lastfmInput = $state('');
  let busy = $state(false);
  let statusMsg = $state<string | null>(null);

  async function doSignIn() {
    busy = true;
    statusMsg = null;
    try {
      await signInWithGoogle();
      await bgStore.refreshPairStatus();
    } catch (err) {
      statusMsg = err instanceof Error ? err.message : 'Sign-in failed';
    } finally {
      busy = false;
    }
  }

  async function connectLastfm() {
    if (!lastfmInput.trim()) return;
    busy = true;
    statusMsg = null;
    try {
      const res = await api.pairLastfmUsername(lastfmInput.trim());
      statusMsg = res.message || 'Last.fm paired.';
      lastfmInput = '';
      await bgStore.refreshPairStatus();
    } catch (err) {
      statusMsg = err instanceof Error ? err.message : 'Last.fm pairing failed';
    } finally {
      busy = false;
    }
  }

  async function connectSpotify() {
    busy = true;
    statusMsg = null;
    try {
      const res = await api.startSpotifyPair(window.location.href);
      const url = res.authorize_url || res.url;
      if (url) window.open(url, '_blank', 'noopener');
    } catch (err) {
      statusMsg = err instanceof Error ? err.message : 'Spotify pairing unavailable';
    } finally {
      busy = false;
    }
  }

  async function disconnect(provider: 'spotify' | 'lastfm') {
    busy = true;
    try {
      await api.disconnectProvider(provider);
      await bgStore.refreshPairStatus();
    } catch {
      // ignore
    } finally {
      busy = false;
    }
  }
</script>

<div class="drawer-backdrop" role="dialog" aria-modal="true" aria-label="Studio Setup">
  <aside class="panel drawer-panel">
    <div class="drawer-head">
      <span class="mono title">STUDIO SETUP & PAIRING</span>
      <button type="button" class="btn-hw" onclick={() => (bgStore.settingsOpen = false)}>Close</button>
    </div>

    <!-- Account -->
    <section class="group">
      <div class="mono lbl">IDENTITY</div>
      {#if bgStore.auth.uid}
        <div class="acct-row">
          <div>
            <strong>{bgStore.auth.displayName || bgStore.auth.email || 'Signed in'}</strong>
            <div class="mono sub">{bgStore.auth.email}</div>
          </div>
          <button type="button" class="btn-hw" onclick={() => signOutGoogle()}>Sign out</button>
        </div>
      {:else}
        <button type="button" class="btn-hw btn-primary" disabled={busy} onclick={doSignIn}>
          Continue with Google
        </button>
      {/if}
    </section>

    <!-- Provider Pairing -->
    {#if bgStore.auth.uid}
      <section class="group">
        <div class="mono lbl">MUSIC PROVIDERS</div>
        <div class="pair-row">
          <span>
            Last.fm:
            <strong class="mono">
              {bgStore.pairStatus?.lastfm.connected
                ? bgStore.pairStatus.lastfm.account || 'Connected'
                : 'Not paired'}
            </strong>
          </span>
          {#if bgStore.pairStatus?.lastfm.connected}
            <button type="button" class="btn-hw" onclick={() => disconnect('lastfm')}>Unpair</button>
          {/if}
        </div>
        {#if !bgStore.pairStatus?.lastfm.connected}
          <form
            class="inline-form"
            onsubmit={(e) => {
              e.preventDefault();
              void connectLastfm();
            }}
          >
            <input type="text" bind:value={lastfmInput} placeholder="Last.fm username" />
            <button type="submit" class="btn-hw" disabled={busy}>Bind</button>
          </form>
        {/if}

        <div class="pair-row">
          <span>
            Spotify:
            <strong class="mono">
              {bgStore.pairStatus?.spotify.connected
                ? bgStore.pairStatus.spotify.account || 'Connected'
                : 'Not paired'}
            </strong>
          </span>
          {#if bgStore.pairStatus?.spotify.connected}
            <button type="button" class="btn-hw" onclick={() => disconnect('spotify')}>Unpair</button>
          {:else}
            <button type="button" class="btn-hw" disabled={busy} onclick={connectSpotify}>
              Pair Spotify
            </button>
          {/if}
        </div>
      </section>
    {/if}

    <!-- Preferences -->
    <section class="group">
      <div class="mono lbl">INSTRUMENT PREFERENCES</div>
      <div class="pref-row palette-pref">
        <span>Studio Palette</span>
        <div class="seg seg-wrap">
          {#each [
            { id: 'system', label: 'Auto' },
            { id: 'daylight', label: 'Daylight' },
            { id: 'helium', label: 'Helium' },
            { id: 'volt', label: 'Volt' },
            { id: 'cyber', label: 'Cyber' },
          ] as mode}
            <button
              type="button"
              class="seg-btn"
              class:active={bgStore.themePref === mode.id}
              onclick={() => bgStore.setThemePref(mode.id as ThemePreference)}
            >
              {mode.label}
            </button>
          {/each}
        </div>
      </div>
      <div class="pref-row">
        <span>Language</span>
        <div class="seg">
          {#each ['en', 'fr', 'nl'] as loc}
            <button
              type="button"
              class="seg-btn mono"
              class:active={bgStore.locale === loc}
              onclick={() => bgStore.setLocale(loc as LocaleCode)}
            >
              {loc.toUpperCase()}
            </button>
          {/each}
        </div>
      </div>
      <div class="pref-row">
        <span>Haptic Detents</span>
        <button
          type="button"
          class="btn-hw"
          onclick={() => (bgStore.hapticsEnabled = !bgStore.hapticsEnabled)}
        >
          {bgStore.hapticsEnabled ? 'ON' : 'OFF'}
        </button>
      </div>
    </section>

    {#if bgStore.auth.uid}
      <section class="group">
        <div class="mono lbl">OPERATIONS</div>
        <button
          type="button"
          class="btn-hw"
          onclick={() => {
            bgStore.settingsOpen = false;
            bgStore.navigate('ops');
          }}
        >
          Open AI Telemetry Inspector (/ops)
        </button>
      </section>
    {/if}

    {#if statusMsg}
      <div class="mono status-msg">{statusMsg}</div>
    {/if}
  </aside>
</div>

<style>
  .drawer-backdrop {
    position: fixed;
    inset: 0;
    z-index: 70;
    background: rgba(2, 6, 23, 0.68);
    display: flex;
    justify-content: flex-end;
  }
  .drawer-panel {
    width: min(420px, 100vw);
    height: 100%;
    border-radius: 0;
    padding: 20px;
    display: flex;
    flex-direction: column;
    gap: 18px;
    overflow-y: auto;
  }
  .drawer-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .title {
    font-size: 12px;
    font-weight: 700;
    color: var(--accent-sky);
  }
  .group {
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding-top: 12px;
    border-top: 1px solid var(--border-hairline);
  }
  .lbl {
    font-size: 10.5px;
    font-weight: 700;
    color: var(--ink-muted);
  }
  .acct-row,
  .pair-row,
  .pref-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    font-size: 13px;
  }
  .sub {
    font-size: 11px;
    color: var(--ink-secondary);
  }
  .inline-form {
    display: flex;
    gap: 8px;
  }
  .inline-form input {
    flex: 1;
    padding: 0 10px;
    min-height: 38px;
    border-radius: 8px;
    border: 1px solid var(--border-hairline);
    background: var(--bg-sunken);
    color: var(--ink-primary);
  }
  .seg {
    display: inline-flex;
    flex-wrap: wrap;
    border: 1px solid var(--border-hairline);
    border-radius: 8px;
    overflow: hidden;
  }
  .palette-pref {
    flex-direction: column;
    align-items: flex-start;
  }
  .seg-wrap {
    width: 100%;
    justify-content: space-between;
  }
  .seg-wrap .seg-btn {
    flex: 1 1 auto;
  }
  .seg-btn {
    padding: 6px 10px;
    border: none;
    background: var(--bg-surface);
    color: var(--ink-secondary);
    cursor: pointer;
    font-size: 12px;
  }
  .seg-btn.active {
    background: var(--accent-sky-soft);
    color: var(--ink-primary);
    font-weight: 700;
  }
  .status-msg {
    font-size: 12px;
    color: var(--accent-gold);
  }
</style>
