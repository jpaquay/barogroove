<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '../lib/api';
  import type { A2uiEnvelope } from '../lib/a2ui/types';
  import { bgStore } from '../lib/stores.svelte';
  import A2uiCardRenderer from '../components/a2ui/A2uiCardRenderer.svelte';

  let envelopes = $state<A2uiEnvelope[] | null>(null);
  let errorMsg = $state<string | null>(null);
  let loading = $state(true);

  async function loadOps() {
    loading = true;
    errorMsg = null;
    try {
      envelopes = await api.telemetrySurface();
    } catch (err) {
      errorMsg = err instanceof Error ? err.message : 'Telemetry access denied';
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    void loadOps();
  });
</script>

<section class="panel ops-panel">
  <div class="ops-head">
    <h2 class="mono title">AI OBSERVABILITY INSPECTOR (/ops)</h2>
    <div class="ops-actions">
      <button type="button" class="btn-hw" onclick={loadOps}>Refresh</button>
      <button type="button" class="btn-hw" onclick={() => bgStore.navigate('stage')}>Back to Stage</button>
    </div>
  </div>

  {#if loading}
    <div class="mono muted" role="status" aria-live="polite">LOADING A2UI TELEMETRY STREAM...</div>
  {:else if errorMsg}
    <div class="err" role="alert">{errorMsg}</div>
  {:else if envelopes}
    <A2uiCardRenderer {envelopes} />
  {/if}
</section>

<style>
  .ops-panel {
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .ops-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }
  .title {
    margin: 0;
    font-size: 12px;
    font-weight: 700;
    color: var(--accent-sky);
  }
  .ops-actions {
    display: flex;
    gap: 8px;
  }
  .muted {
    font-size: 12px;
    color: var(--ink-secondary);
  }
  .err {
    color: var(--accent-rose);
    font-size: 13px;
  }
</style>
