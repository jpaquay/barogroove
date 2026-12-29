<script lang="ts">
  import { bgStore } from '../../lib/stores.svelte';
</script>

<section id="section-sky" class="panel geocache-card" aria-label={bgStore.t.geocacheSectionLabel}>
  <div class="top-row">
    <div class="loc-meta">
      <span class="mono label">WORLD STREET-ART GEO-CACHE</span>
      <div class="city-line">
        <strong>{bgStore.geocache?.name || 'Parcours BD Comic Strip Trail'}</strong>
        <span class="mono time-pill">{bgStore.geocache?.local_time || 'LOCAL'}</span>
      </div>
      {#if bgStore.geocache?.artist_highlight}
        <span class="artist">{bgStore.geocache.city}, {bgStore.geocache.country} · {bgStore.geocache.artist_highlight}</span>
      {/if}
    </div>

    <button
      type="button"
      class="btn-hw teleport-btn"
      disabled={bgStore.loadingStage}
      onclick={() => bgStore.teleportRandom()}
    >
      ✦ {bgStore.t.teleport}
    </button>
  </div>

  <div class="controls-row">
    <select
      aria-label={bgStore.t.geocacheSelectLabel}
      class="geo-select"
      value={bgStore.geocache?.id || ''}
      onchange={(e) => {
        const val = (e.target as HTMLSelectElement).value;
        if (val) void bgStore.selectGeocache(val);
      }}
    >
      {#each bgStore.geocaches as gc}
        <option value={gc.id}>{gc.city} — {gc.name} ({gc.local_time})</option>
      {/each}
    </select>

    {#if bgStore.geocache?.vibe_tags?.length}
      <div class="vibes">
        {#each bgStore.geocache.vibe_tags as tag}
          <span class="mono vibe-pill">#{tag}</span>
        {/each}
      </div>
    {/if}
  </div>
</section>

<style>
  .geocache-card {
    scroll-margin-top: 96px;
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .top-row {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 12px;
  }
  .loc-meta {
    display: flex;
    flex-direction: column;
    gap: 3px;
    min-width: 0;
  }
  .label {
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--ink-muted);
  }
  .city-line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    font-size: 15px;
  }
  .time-pill {
    font-size: 11px;
    padding: 2px 7px;
    border-radius: 6px;
    background: var(--accent-sky-soft);
    color: var(--accent-sky);
    font-weight: 600;
  }
  .artist {
    font-size: 12.5px;
    color: var(--ink-secondary);
  }
  .teleport-btn {
    flex-shrink: 0;
    border-color: var(--accent-sky);
    color: var(--accent-sky);
  }
  .controls-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }
  .geo-select {
    flex: 1 1 220px;
    width: 100%;
    max-width: 100%;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-height: 40px;
    padding: 0 10px;
    border-radius: 8px;
    border: 1px solid var(--border-input);
    background: var(--bg-sunken);
    color: var(--ink-primary);
    font-size: 13px;
  }
  .vibes {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
  }
  .vibe-pill {
    font-size: 11px;
    color: var(--ink-secondary);
    background: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-radius: 6px;
    padding: 2px 7px;
  }
</style>
