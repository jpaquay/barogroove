<script lang="ts">
  import { onMount } from 'svelte';
  import { api, type AdvisorLiveResponse, type AdvisorSuggestion } from '../../lib/api';
  import { previewPlayer } from '../../lib/audio/player';
  import { bgStore } from '../../lib/stores.svelte';
  import { isVoiceSupported, startVoiceCapture } from '../../lib/voice';
  import A2uiCardRenderer from '../a2ui/A2uiCardRenderer.svelte';

  let prompt = $state('');
  let busy = $state(false);
  let listening = $state(false);
  let stopVoice: (() => void) | null = null;
  let suggestions = $state<AdvisorSuggestion[]>([]);
  let lastReply = $state<AdvisorLiveResponse | null>(null);
  let errMsg = $state<string | null>(null);

  onMount(() => {
    const onKey = (ev: KeyboardEvent) => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === 'k') {
        ev.preventDefault();
        void openSheet();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  async function openSheet() {
    bgStore.advisorOpen = !bgStore.advisorOpen;
    if (bgStore.advisorOpen && suggestions.length === 0) {
      try {
        suggestions = await api.advisorSuggestions();
      } catch {
        suggestions = [];
      }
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

<div class="advisor-anchor">
  {#if bgStore.advisorOpen}
    <div class="panel advisor-sheet" role="dialog" aria-label="Gemini Live Advisor">
      <div class="sheet-head">
        <span class="mono title">GEMINI HELIUM ADVISOR</span>
        <button type="button" class="close-btn" onclick={() => (bgStore.advisorOpen = false)}>
          ✕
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
        <div class="reply-box">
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
        <div class="err-box">{errMsg}</div>
      {/if}

      <form
        class="prompt-row"
        onsubmit={(e) => {
          e.preventDefault();
          void sendPrompt();
        }}
      >
        <input
          type="text"
          bind:value={prompt}
          placeholder="Teleport to Tokyo night, storm front..."
          aria-label="Ask BAROGROOVE advisor"
        />
        {#if isVoiceSupported()}
          <button type="button" class="btn-hw" class:listening onclick={toggleVoice}>
            {listening ? '●' : 'Mic'}
          </button>
        {/if}
        <button type="submit" class="btn-hw btn-primary" disabled={busy}>
          {busy ? '...' : 'Go'}
        </button>
      </form>
    </div>
  {/if}

  <button type="button" class="btn-hw advisor-pill" onclick={openSheet}>
    <span class="led"></span>
    <span class="mono">{bgStore.t.askAdvisor}</span>
  </button>
</div>

<style>
  .advisor-anchor {
    position: fixed;
    right: 18px;
    bottom: 18px;
    z-index: 45;
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 10px;
  }
  .advisor-pill {
    border-radius: 999px;
    box-shadow: var(--shadow-chassis);
  }
  .advisor-sheet {
    width: min(400px, calc(100vw - 32px));
    padding: 14px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .sheet-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .title {
    font-size: 11px;
    font-weight: 700;
    color: var(--accent-sky);
  }
  .close-btn {
    background: none;
    border: none;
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
    border: 1px solid var(--border-hairline);
    background: var(--bg-sunken);
    color: var(--ink-primary);
    font-size: 13px;
  }
  .listening {
    border-color: var(--accent-orange);
    color: var(--accent-orange);
  }
</style>
