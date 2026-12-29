<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { api, type AdvisorLiveResponse, type AdvisorSuggestion } from '../../lib/api';
  import { previewPlayer } from '../../lib/audio/player';
  import { bgStore } from '../../lib/stores.svelte';
  import { isVoiceSupported, startVoiceCapture } from '../../lib/voice';
  import A2uiCardRenderer from '../a2ui/A2uiCardRenderer.svelte';

  let dialogEl: HTMLDialogElement | undefined = $state();
  let closeBtn: HTMLButtonElement | undefined = $state();
  let pillBtn: HTMLButtonElement | undefined = $state();
  let promptInput: HTMLInputElement | undefined = $state();
  let previousFocus: HTMLElement | null = null;
  let prompt = $state('');
  let busy = $state(false);
  let listening = $state(false);
  let stopVoice: (() => void) | null = null;
  let suggestions = $state<AdvisorSuggestion[]>([]);
  let lastReply = $state<AdvisorLiveResponse | null>(null);
  let errMsg = $state<string | null>(null);

  function closeSheet() {
    if (dialogEl) {
      if (typeof dialogEl.close === 'function' && dialogEl.open) {
        dialogEl.close();
      } else {
        dialogEl.removeAttribute('open');
      }
    }
    bgStore.advisorOpen = false;
    (previousFocus ?? pillBtn)?.focus();
    previousFocus = null;
  }

  function onDialogKeyDown(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      closeSheet();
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

  onMount(() => {
    const onKey = (ev: KeyboardEvent) => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === 'k') {
        ev.preventDefault();
        if (bgStore.advisorOpen) {
          closeSheet();
        } else {
          bgStore.advisorOpen = true;
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  $effect(() => {
    const isOpen = bgStore.advisorOpen;
    const dlg = dialogEl;
    untrack(() => {
      if (isOpen && dlg) {
        if (!previousFocus && typeof document !== 'undefined') {
          previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        }
        if (typeof dlg.showModal === 'function') {
          if (!dlg.open) dlg.showModal();
        } else {
          dlg.setAttribute('open', '');
        }
        setTimeout(() => {
          (promptInput ?? closeBtn)?.focus();
        }, 0);
        if (suggestions.length === 0) {
          void api
            .advisorSuggestions()
            .then((res) => {
              suggestions = res;
            })
            .catch(() => {
              suggestions = [];
            });
        }
      } else if (!isOpen && dlg) {
        if (typeof dlg.close === 'function' && dlg.open) {
          dlg.close();
        } else {
          dlg.removeAttribute('open');
        }
      }
    });
  });

  function openSheet() {
    if (bgStore.advisorOpen) {
      closeSheet();
    } else {
      bgStore.advisorOpen = true;
    }
  }

  function toggleVoice() {
    if (listening) {
      stopVoice?.();
      listening = false;
      return;
    }
    listening = true;
    errMsg = null;
    stopVoice = startVoiceCapture({
      lang: bgStore.locale === 'fr' ? 'fr-FR' : bgStore.locale === 'nl' ? 'nl-NL' : 'en-US',
      onTranscript: (text) => {
        prompt = text;
        void sendPrompt(text);
      },
      onError: (reason) => {
        errMsg = reason;
      },
      onEnd: () => {
        listening = false;
      },
    });
  }

  async function sendPrompt(text = prompt) {
    const clean = text.trim();
    if (!clean) return;
    busy = true;
    errMsg = null;
    try {
      const res = await api.advisorLive({
        prompt: clean,
        current_geocache_id: bgStore.geocache?.id ?? null,
        current_theme_id: bgStore.selectedThemeId,
        current_genre_id: bgStore.selectedGenreId,
        auto_forge: true,
      });
      lastReply = res;
      if (res.selected_geocache) bgStore.geocache = res.selected_geocache;
      if (res.selected_theme_id) bgStore.selectedThemeId = res.selected_theme_id;
      if (res.selected_genre_id) bgStore.selectedGenreId = res.selected_genre_id;
      if (res.forge_result?.playlist) {
        bgStore.playlist = res.forge_result.playlist;
        previewPlayer.setPlaylist(res.forge_result.playlist.tracks || []);
      }
    } catch (err) {
      errMsg =
        err instanceof Error && err.message.includes('401')
          ? 'Sign in under SETUP to invoke the live Gemini Advisor.'
          : err instanceof Error
            ? err.message
            : 'Advisor unavailable';
    } finally {
      busy = false;
    }
  }
</script>

<dialog
  bind:this={dialogEl}
  id="advisor-dialog"
  class="panel advisor-dialog"
  aria-labelledby="advisor-sheet-title"
  oncancel={(e) => {
    e.preventDefault();
    closeSheet();
  }}
  onclick={(e) => {
    if (e.target === dialogEl) closeSheet();
  }}
  onkeydown={onDialogKeyDown}
>
  <div id="advisor-sheet" class="advisor-sheet">
    <div class="sheet-head">
      <h2 id="advisor-sheet-title" class="mono title">{bgStore.t.advisorTitle}</h2>
      <button
        bind:this={closeBtn}
        type="button"
        class="close-btn"
        aria-label={bgStore.t.advisorCloseLabel}
        onclick={closeSheet}
      >
        <span aria-hidden="true">✕</span>
      </button>
    </div>

    {#if suggestions.length > 0 && !lastReply}
      <div class="sug-list">
        {#each suggestions as s}
          <button
            type="button"
            class="sug-btn"
            onclick={() => {
              prompt = s.prompt;
              void sendPrompt(s.prompt);
            }}
          >
            <span class="mono badge">{s.badge}</span>
            <span>{s.title}</span>
          </button>
        {/each}
      </div>
    {/if}

    {#if lastReply}
      <div class="reply-box" role="status" aria-live="polite">
        <div class="mono meta">{lastReply.model_used} · {Math.round(lastReply.latency_ms)} ms</div>
        <p>{lastReply.reply_text}</p>
        {#if lastReply.actions_executed.length > 0}
          <div class="actions">
            {#each lastReply.actions_executed as act}
              <span class="mono act-pill">{act.label}</span>
            {/each}
          </div>
        {/if}
        {#if lastReply.forge_result?.playlist}
          <A2uiCardRenderer
            envelopes={[
              {
                createSurface: { surfaceId: 'advisor-forge' },
              },
              {
                updateComponents: {
                  surfaceId: 'advisor-forge',
                  components: [
                    {
                      id: 'root',
                      component: 'RationaleCard',
                      headline: lastReply.forge_result.playlist.title,
                      body: `${lastReply.forge_result.playlist.tracks.length} tracks forged`,
                    },
                  ],
                },
              },
            ]}
          />
        {/if}
      </div>
    {/if}

    {#if errMsg}
      <div class="err-box" role="alert">{errMsg}</div>
    {/if}

    <form
      class="prompt-row"
      onsubmit={(e) => {
        e.preventDefault();
        void sendPrompt();
      }}
    >
      <label class="sr-only" for="advisor-prompt-input">{bgStore.t.advisorInputLabel}</label>
      <input
        bind:this={promptInput}
        id="advisor-prompt-input"
        type="text"
        bind:value={prompt}
        placeholder="Teleport to Tokyo night, storm front..."
        aria-label={bgStore.t.advisorInputLabel}
      />
      {#if isVoiceSupported()}
        <button
          type="button"
          class="btn-hw"
          class:listening
          aria-pressed={listening}
          aria-label={listening ? 'Stop voice input' : 'Start voice input'}
          onclick={toggleVoice}
        >
          {listening ? '●' : 'Mic'}
        </button>
      {/if}
      <button type="submit" class="btn-hw btn-primary" disabled={busy}>
        {busy ? '...' : 'Go'}
      </button>
    </form>
  </div>
</dialog>

<aside class="advisor-anchor" aria-label={bgStore.t.advisorTitle}>
  <button
    bind:this={pillBtn}
    type="button"
    class="btn-hw advisor-pill"
    aria-haspopup="dialog"
    aria-expanded={bgStore.advisorOpen}
    aria-controls="advisor-dialog"
    onclick={openSheet}
  >
    <span class="led" aria-hidden="true"></span>
    <span class="mono">{bgStore.t.askAdvisor}</span>
  </button>
</aside>

<style>
  .advisor-anchor {
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 10px;
    width: 100%;
  }
  .advisor-pill {
    border-radius: 999px;
    box-shadow: var(--shadow-chassis);
  }
  .advisor-dialog {
    width: min(440px, calc(100vw - 2rem));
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
  .advisor-dialog::backdrop {
    background: rgba(2, 6, 23, 0.72);
    backdrop-filter: blur(4px);
  }
  .advisor-sheet {
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .sheet-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .title {
    margin: 0;
    font-size: 11px;
    font-weight: 700;
    color: var(--accent-sky);
  }
  .close-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 32px;
    min-height: 32px;
    border-radius: 8px;
    background: none;
    border: 1px solid transparent;
    color: var(--ink-secondary);
    cursor: pointer;
    font-size: 15px;
  }
  .sug-list {
    display: flex;
    flex-direction: column;
    gap: 6px;
    max-height: 180px;
    overflow-y: auto;
  }
  .sug-btn {
    text-align: left;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid var(--border-hairline);
    background: var(--bg-surface);
    color: var(--ink-primary);
    cursor: pointer;
    display: flex;
    flex-direction: column;
    gap: 3px;
    font-size: 12.5px;
  }
  .badge {
    font-size: 10px;
    color: var(--accent-gold);
  }
  .reply-box {
    background: var(--bg-sunken);
    border: 1px solid var(--border-hairline);
    border-radius: 8px;
    padding: 10px;
    font-size: 13px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    max-height: 220px;
    overflow-y: auto;
  }
  .reply-box p {
    margin: 0;
  }
  .meta {
    font-size: 10.5px;
    color: var(--ink-muted);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }
  .act-pill {
    font-size: 10.5px;
    padding: 2px 6px;
    border-radius: 4px;
    background: var(--accent-sky-soft);
    color: var(--accent-sky);
  }
  .err-box {
    font-size: 12px;
    color: var(--accent-rose);
  }
  .prompt-row {
    display: flex;
    gap: 6px;
  }
  .prompt-row input {
    flex: 1;
    min-width: 0;
    padding: 0 10px;
    min-height: 38px;
    border-radius: 8px;
    border: 1px solid var(--border-input);
    background: var(--bg-sunken);
    color: var(--ink-primary);
    font-size: 13px;
  }
  .listening {
    border-color: var(--accent-orange);
    color: var(--accent-orange);
  }
</style>
