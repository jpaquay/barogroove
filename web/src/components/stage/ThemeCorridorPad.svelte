<script lang="ts">
  import { bgStore } from '../../lib/stores.svelte';
</script>

<section id="section-theme" class="panel pad-card" aria-label={bgStore.t.themePadSectionLabel}>
  <div class="pad-header">
    <span class="mono section-title">THEME LENS</span>
    <span class="mono suggest-note">SKY SUGGESTS: {bgStore.suggestedThemeId.replaceAll('_', ' ').toUpperCase()}</span>
  </div>

  <div class="theme-grid">
    {#each bgStore.themes as theme}
      {@const active = bgStore.selectedThemeId === theme.id}
      {@const suggested = bgStore.suggestedThemeId === theme.id}
      <button
        type="button"
        class="theme-pad interactive-lift"
        class:active
        aria-pressed={active}
        data-pad-theme={theme.id}
        onclick={() => {
          bgStore.setSelectedTheme(theme.id);
          void bgStore.runSimulateNow();
        }}
      >
        <div class="pad-top">
          <span class="pad-name-wrap">
            <span class="pad-swatch"></span>
            <span class="pad-name">{theme.name}</span>
          </span>
          {#if suggested}
            <span class="led-dot" title="Recommended by current sky"></span>
          {/if}
        </div>
        <span class="pad-tag">{theme.tagline}</span>
      </button>
    {/each}
  </div>

  <div class="corridor-row">
    <span class="mono section-title">CORRIDOR</span>
    <div class="corridor-pills">
      {#each bgStore.genres as g}
        <button
          type="button"
          class="corridor-pill"
          class:active={bgStore.selectedGenreId === g.id}
          aria-pressed={bgStore.selectedGenreId === g.id}
          onclick={() => {
            bgStore.selectedGenreId = g.id;
            void bgStore.runSimulateNow();
          }}
        >
          {g.name}
        </button>
      {/each}
    </div>
  </div>

  <button
    type="button"
    class="btn-hw btn-primary forge-cta"
    disabled={bgStore.forging}
    onclick={async () => {
      await bgStore.forgeCurrent();
      if (typeof window !== 'undefined' && window.innerWidth <= 960) {
        const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
        document.getElementById('section-setlist')?.scrollIntoView({
          behavior: reduced ? 'auto' : 'smooth',
          block: 'start',
        });
      }
    }}
  >
    <span>{bgStore.forging ? bgStore.t.forgingBtn : bgStore.t.forgeBtn}</span>
    <span class="mono arrow">→</span>
  </button>
</section>

<style>
  .pad-card {
    scroll-margin-top: 96px;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .pad-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .section-title {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--ink-secondary);
  }
  .suggest-note {
    font-size: 10.5px;
    color: var(--accent-gold);
  }
  .theme-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 8px;
  }
  @media (max-width: 780px) {
    .theme-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
  .theme-pad {
    position: relative;
    overflow: hidden;
    text-align: left;
    padding: 10px 11px;
    border-radius: var(--radius-module);
    border: 1px solid var(--border-hairline);
    border-top: 2px solid var(--theme-accent);
    background: var(--bg-surface);
    color: var(--ink-primary);
    cursor: pointer;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .theme-pad:hover {
    border-color: var(--theme-accent);
    box-shadow: 0 10px 22px -10px var(--theme-glow);
  }
  .theme-pad.active {
    border-color: var(--theme-accent);
    background: var(--theme-soft);
    box-shadow: 0 0 0 1px var(--theme-accent), 0 10px 24px -10px var(--theme-glow);
  }
  .pad-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
  }
  .pad-name-wrap {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }
  .pad-swatch {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: linear-gradient(135deg, var(--theme-accent), var(--theme-accent-2));
    box-shadow: 0 0 8px var(--theme-glow);
    flex-shrink: 0;
  }
  .pad-name {
    font-size: 13px;
    font-weight: 700;
  }
  .led-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--accent-gold);
    box-shadow: 0 0 6px var(--accent-gold);
    flex-shrink: 0;
  }
  .pad-tag {
    font-size: 11px;
    color: var(--ink-secondary);
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .corridor-row {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .corridor-pills {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .corridor-pill {
    min-height: 30px;
    padding: 5px 10px;
    border-radius: var(--radius-pill);
    border: 1px solid var(--border-input);
    background: var(--bg-sunken);
    color: var(--ink-secondary);
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .corridor-pill.active {
    border-color: var(--accent-sky);
    background: var(--accent-sky-soft);
    color: var(--ink-primary);
  }
  .forge-cta {
    width: 100%;
    min-height: 48px;
    font-size: 14px;
    letter-spacing: 0.06em;
  }
</style>
