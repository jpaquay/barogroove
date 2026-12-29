<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import {
    api,
    type DiscoverCapabilities,
    type DiscoverIdentifyResponse,
  } from '../../lib/api';
  import { previewPlayer } from '../../lib/audio/player';
  import { bgStore } from '../../lib/stores.svelte';

  let dialogEl: HTMLDialogElement | undefined = $state();
  let closeBtn: HTMLButtonElement | undefined = $state();
  let previousFocus: HTMLElement | null = null;
  let tab = $state<'mic' | 'companion'>('mic');
  let micMode = $state<'listen' | 'hum'>('listen');
  let pasteInput = $state('');
  let recording = $state(false);
  let busy = $state(false);
  let statusMsg = $state<string | null>(null);
  let errorMsg = $state<string | null>(null);
  let caps = $state<DiscoverCapabilities | null>(null);
  let lastResult = $state<DiscoverIdentifyResponse | null>(null);

  let waveCanvas: HTMLCanvasElement | undefined = $state();
  let mediaRecorder: MediaRecorder | null = null;
  let audioCtx: AudioContext | null = null;
  let analyser: AnalyserNode | null = null;
  let micStream: MediaStream | null = null;
  let stopTimer: ReturnType<typeof setTimeout> | null = null;
  let rafId = 0;

  function closeModal() {
    if (dialogEl && typeof dialogEl.close === 'function' && dialogEl.open) {
      dialogEl.close();
    } else if (dialogEl) {
      dialogEl.removeAttribute('open');
    }
    bgStore.discoverOpen = false;
    previousFocus?.focus();
    previousFocus = null;
  }

  function onDialogKeyDown(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      closeModal();
      return;
    }
    if (e.key !== 'Tab' || !dialogEl) return;
    const focusables = Array.from(
      dialogEl.querySelectorAll<HTMLElement>(
        'a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'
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

  onMount(async () => {
    previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (dialogEl) {
      if (typeof dialogEl.showModal === 'function') {
        if (!dialogEl.open) dialogEl.showModal();
      } else {
        dialogEl.setAttribute('open', '');
      }
      closeBtn?.focus();
    }
    try {
      caps = await api.discoverCapabilities();
    } catch {
      caps = null;
    }
  });

  onDestroy(() => {
    stopStream();
    if (dialogEl && typeof dialogEl.close === 'function' && dialogEl.open) {
      dialogEl.close();
    }
  });

  function stopStream() {
    if (stopTimer) {
      clearTimeout(stopTimer);
      stopTimer = null;
    }
    cancelAnimationFrame(rafId);
    if (micStream) {
      for (const track of micStream.getTracks()) track.stop();
      micStream = null;
    }
    if (audioCtx) {
      void audioCtx.close().catch(() => {});
      audioCtx = null;
    }
    analyser = null;
  }

  function drawWaveform() {
    if (!waveCanvas || !analyser || !recording) return;
    const ctx = waveCanvas.getContext('2d');
    if (!ctx) return;
    const bins = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(bins);
    const { width, height } = waveCanvas;
    ctx.clearRect(0, 0, width, height);
    const barCount = 24;
    const gap = 4;
    const barW = Math.max(4, (width - (barCount - 1) * gap) / barCount);
    for (let i = 0; i < barCount; i += 1) {
      const val = (bins[i * 2] ?? 0) / 255;
      const barH = Math.max(4, val * (height - 8));
      const x = i * (barW + gap);
      const y = (height - barH) / 2;
      ctx.fillStyle = micMode === 'hum' ? '#facc15' : '#00d4aa';
      ctx.fillRect(x, y, barW, barH);
    }
    const reduceMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    if (!reduceMotion) {
      rafId = requestAnimationFrame(drawWaveform);
    }
  }

  async function toggleRecord() {
    if (recording) {
      mediaRecorder?.stop();
      return;
    }
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      errorMsg = 'Microphone capture unavailable in this browser; try Companion / Paste below.';
      return;
    }
    errorMsg = null;
    statusMsg = micMode === 'hum' ? 'Hum or sing ~6-10s of the melody...' : 'Listening to room audio...';
    lastResult = null;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      micStream = stream;
      const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      if (Ctx) {
        audioCtx = new Ctx();
        const src = audioCtx.createMediaStreamSource(stream);
        analyser = audioCtx.createAnalyser();
        analyser.fftSize = 64;
        src.connect(analyser);
      }

      const mime = MediaRecorder.isTypeSupported('audio/webm') ? 'audio/webm' : 'audio/ogg';
      const chunks: BlobPart[] = [];
      mediaRecorder = new MediaRecorder(stream, { mimeType: mime });
      mediaRecorder.ondataavailable = (ev) => {
        if (ev.data.size > 0) chunks.push(ev.data);
      };
      mediaRecorder.onstop = () => {
        recording = false;
        stopStream();
        const blob = new Blob(chunks, { type: mime });
        void submitAudioBlob(blob, mime);
      };
      recording = true;
      mediaRecorder.start();
      drawWaveform();
      stopTimer = setTimeout(() => {
        if (recording) mediaRecorder?.stop();
      }, 9500);
    } catch (err) {
      recording = false;
      stopStream();
      errorMsg = err instanceof Error ? err.message : 'Microphone access denied.';
    }
  }

  async function submitAudioBlob(blob: Blob, mime: string) {
    busy = true;
    statusMsg = 'Analyzing audio with Gemini 4 & forging matching setlist...';
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(new Error('Failed to read recorded audio.'));
        reader.readAsDataURL(blob);
      });
      const res = await api.discoverIdentify({
        mode: micMode,
        audio_base64: dataUrl,
        audio_mime_type: mime,
        geocache_id: bgStore.geocache?.id ?? null,
        auto_forge: true,
        length: 14,
      });
      applyDiscoveryResponse(res);
    } catch (err) {
      errorMsg =
        err instanceof Error && err.message.includes('401')
          ? 'Sign in under SETUP to run live Audio Discovery.'
          : err instanceof Error
            ? err.message
            : 'Audio discovery failed.';
      statusMsg = null;
    } finally {
      busy = false;
    }
  }

  async function forgeFromPaste() {
    if (!pasteInput.trim() || busy) return;
    busy = true;
    errorMsg = null;
    statusMsg = 'Extracting discovery vibe & forging setlist...';
    try {
      const res = await api.discoverIdentify({
        mode: 'paste',
        query_text: pasteInput.trim(),
        geocache_id: bgStore.geocache?.id ?? null,
        auto_forge: true,
        length: 14,
      });
      applyDiscoveryResponse(res);
    } catch (err) {
      errorMsg =
        err instanceof Error && err.message.includes('401')
          ? 'Sign in under SETUP to forge from SoundHound / Google discovery.'
          : err instanceof Error
            ? err.message
            : 'Discovery forge failed.';
      statusMsg = null;
    } finally {
      busy = false;
    }
  }

  function applyDiscoveryResponse(res: DiscoverIdentifyResponse) {
    lastResult = res;
    statusMsg = res.mood_summary;
    if (res.recommended_theme_id) bgStore.setSelectedTheme(res.recommended_theme_id);
    if (res.recommended_genre_id) bgStore.selectedGenreId = res.recommended_genre_id;
    if (res.forge_result?.playlist) {
      bgStore.playlist = res.forge_result.playlist;
      previewPlayer.setPlaylist(res.forge_result.playlist.tracks || []);
    }
  }
</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog panel"
  aria-labelledby="discover-modal-title"
  oncancel={(e) => {
    e.preventDefault();
    closeModal();
  }}
  onclick={(e) => {
    if (e.target === dialogEl) closeModal();
  }}
  onkeydown={onDialogKeyDown}
>
  <section class="discover-card">
    <div class="head">
      <div>
        <span class="mono kicker">LIVE AUDIO &amp; HUM DISCOVERY STUDIO</span>
        <h2 id="discover-modal-title">{bgStore.t.discoverTitle}</h2>
      </div>
      <button
        bind:this={closeBtn}
        type="button"
        class="btn-hw"
        aria-label="Close Discover Studio"
        onclick={closeModal}
      >
        {bgStore.t.closeBtn}
      </button>
    </div>

    <div class="tab-bar">
      <button
        type="button"
        class="tab-btn mono"
        class:active={tab === 'mic'}
        aria-pressed={tab === 'mic'}
        onclick={() => (tab = 'mic')}
      >
        Listen / Hum (Mic)
      </button>
      <button
        type="button"
        class="tab-btn mono"
        class:active={tab === 'companion'}
        aria-pressed={tab === 'companion'}
        onclick={() => (tab = 'companion')}
      >
        SoundHound & Google Hum
      </button>
    </div>

    {#if tab === 'mic'}
      <div class="mode-switch">
        <button
          type="button"
          class="chip-btn"
          class:active={micMode === 'listen'}
          aria-pressed={micMode === 'listen'}
          onclick={() => (micMode = 'listen')}
        >
          Room Song (Listen)
        </button>
        <button
          type="button"
          class="chip-btn"
          class:active={micMode === 'hum'}
          aria-pressed={micMode === 'hum'}
          onclick={() => (micMode = 'hum')}
        >
          Hum / Sing Melody
        </button>
      </div>

      <div class="mic-stage">
        <button
          type="button"
          class="rec-btn mono"
          class:recording
          aria-pressed={recording}
          disabled={busy}
          onclick={toggleRecord}
        >
          {recording ? '■ STOP & FORGE' : busy ? 'ANALYZING...' : micMode === 'hum' ? '● START HUMMING' : '● LISTEN NOW'}
        </button>
        <canvas bind:this={waveCanvas} width="320" height="44" class="wave-canvas" aria-hidden="true"></canvas>
      </div>
    {:else}
      <div class="companion-box">
        <div class="cap-row mono">
          <span class="cap-pill ok">Gemini Audio: {caps?.gemini_audio === false ? 'Offline' : 'Active'}</span>
          <span class="cap-pill" class:ok={Boolean(caps?.soundhound_houndify)}>
            SoundHound / Houndify: {caps?.soundhound_houndify ? 'API Connected' : 'Companion Mode'}
          </span>
          <span class="cap-pill">Google Hum: Browser Companion (no public API)</span>
        </div>

        <div class="launcher-row">
          <a
            class="btn-hw"
            href="https://www.google.com/search?q=hum+to+search"
            target="_blank"
            rel="noopener noreferrer"
          >
            Open Google Hum-to-Search ↗
          </a>
          <a
            class="btn-hw"
            href="https://www.soundhound.com/"
            target="_blank"
            rel="noopener noreferrer"
          >
            Open SoundHound ↗
          </a>
        </div>

        <form
          class="paste-form"
          onsubmit={(e) => {
            e.preventDefault();
            void forgeFromPaste();
          }}
        >
          <input
            type="text"
            bind:value={pasteInput}
            placeholder="Paste SoundHound / Google match or 'Artist - Title'..."
            aria-label="Paste discovered song or SoundHound link"
          />
          <button type="submit" class="btn-hw btn-primary" disabled={busy}>
            {busy ? 'Forging...' : '⚡ Forge Setlist'}
          </button>
        </form>
      </div>
    {/if}

    {#if statusMsg}
      <div class="status-box" role="status">
        {#if lastResult?.artist && lastResult?.title}
          <div class="mono match-title">
            ✓ {lastResult.artist} — {lastResult.title}
            {#if lastResult.estimated_bpm} · ~{Math.round(lastResult.estimated_bpm)} BPM{/if}
          </div>
        {/if}
        <p>{statusMsg}</p>
        {#if lastResult?.forge_result?.playlist}
          <button
            type="button"
            class="btn-hw btn-primary"
            onclick={closeModal}
          >
            Load "{lastResult.forge_result.playlist.title}" on Stage →
          </button>
        {/if}
      </div>
    {/if}

    {#if errorMsg}
      <div class="err-box" role="alert">{errorMsg}</div>
    {/if}
  </section>
</dialog>

<style>
  .modal-dialog {
    width: min(560px, calc(100% - 2rem));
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
    background: rgba(2, 6, 23, 0.74);
    backdrop-filter: blur(4px);
  }
  .discover-card {
    padding: 20px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
  }
  .kicker {
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--accent-secondary);
  }
  h2 {
    margin: 4px 0 0;
    font-size: 18px;
  }
  .tab-bar {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 6px;
    background: var(--bg-sunken);
    padding: 4px;
    border-radius: 10px;
  }
  .tab-btn {
    padding: 8px 10px;
    border: none;
    border-radius: 7px;
    background: transparent;
    color: var(--ink-secondary);
    font-size: 11.5px;
    font-weight: 700;
    cursor: pointer;
  }
  .tab-btn.active {
    background: var(--bg-elevated);
    color: var(--ink-primary);
  }
  .mode-switch,
  .launcher-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .chip-btn {
    border: 1px solid var(--border-hairline);
    background: var(--bg-surface);
    color: var(--ink-secondary);
    border-radius: var(--radius-pill);
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .chip-btn.active {
    border-color: var(--accent-primary);
    background: var(--accent-indigo-soft);
    color: var(--ink-primary);
  }
  .mic-stage {
    padding: 16px;
    border-radius: var(--radius-module);
    background: var(--bg-sunken);
    border: 1px solid var(--border-hairline);
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 12px;
  }
  .rec-btn {
    min-height: 46px;
    padding: 0 22px;
    border-radius: var(--radius-pill);
    border: none;
    background: var(--btn-primary-bg);
    color: var(--primary-fg);
    font-size: 13px;
    font-weight: 700;
    cursor: pointer;
  }
  .rec-btn.recording {
    background: var(--accent-rose);
    color: #ffffff;
  }
  .wave-canvas {
    width: 100%;
    max-width: 320px;
    height: 44px;
    border-radius: 6px;
    background: var(--bg-surface);
  }
  .companion-box {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .cap-row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    font-size: 10.5px;
  }
  .cap-pill {
    padding: 4px 9px;
    border-radius: var(--radius-pill);
    background: var(--bg-sunken);
    color: var(--ink-secondary);
    border: 1px solid var(--border-hairline);
  }
  .cap-pill.ok {
    border-color: var(--accent-green);
    color: var(--accent-green);
  }
  .launcher-row a {
    text-decoration: none;
  }
  .paste-form {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .paste-form input {
    flex: 1 1 240px;
    min-height: 40px;
    padding: 0 12px;
    border-radius: 8px;
    border: 1px solid var(--border-input);
    background: var(--bg-sunken);
    color: var(--ink-primary);
  }
  .status-box {
    padding: 12px;
    border-radius: 10px;
    background: var(--accent-green-soft);
    border: 1px solid var(--accent-green);
    display: flex;
    flex-direction: column;
    gap: 8px;
    font-size: 13px;
  }
  .status-box p {
    margin: 0;
  }
  .match-title {
    font-size: 12.5px;
    font-weight: 700;
    color: var(--accent-secondary);
  }
  .err-box {
    padding: 10px 12px;
    border-radius: 8px;
    background: var(--accent-rose-soft);
    border: 1px solid var(--accent-rose);
    font-size: 12.5px;
  }
</style>
