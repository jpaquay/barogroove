<script lang="ts">
  import {
    parseA2uiEnvelopes,
    resolveA2uiValue,
    type A2uiComponentDef,
    type A2uiEnvelope,
  } from '../../lib/a2ui/types';
  import Self from './A2uiCardRenderer.svelte';

  let {
    envelopes = [],
    componentId,
    parsed,
    itemScope,
  }: {
    envelopes?: A2uiEnvelope[];
    componentId?: string;
    parsed?: ReturnType<typeof parseA2uiEnvelopes>;
    itemScope?: Record<string, unknown>;
  } = $props();

  const surface = $derived(parsed ?? parseA2uiEnvelopes(envelopes));
  const targetId = $derived(componentId ?? surface.rootId);
  const node = $derived<A2uiComponentDef | undefined>(surface.components.get(targetId));

  function val(prop: string): unknown {
    if (!node) return undefined;
    return resolveA2uiValue(node[prop], surface.dataModel, itemScope);
  }

  function str(prop: string, fallback = ''): string {
    const v = val(prop);
    return typeof v === 'string' ? v : v != null ? String(v) : fallback;
  }

  function childIds(): string[] {
    if (!node) return [];
    const raw = node.children ?? node.spokes ?? node.items ?? node.tracks ?? node.entries;
    if (Array.isArray(raw)) {
      return raw.filter((c): c is string => typeof c === 'string');
    }
    return [];
  }

  function templateInfo(): { componentId: string; path: string } | null {
    if (!node) return null;
    for (const key of ['children', 'spokes', 'items', 'tracks', 'entries']) {
      const raw = node[key];
      if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
        const obj = raw as Record<string, unknown>;
        if (typeof obj.componentId === 'string' && typeof obj.path === 'string') {
          return { componentId: obj.componentId, path: obj.path };
        }
      }
    }
    return null;
  }

  function templateItems(): Record<string, unknown>[] {
    const tpl = templateInfo();
    if (!tpl) return [];
    const resolved = resolveA2uiValue({ path: tpl.path }, surface.dataModel, itemScope);
    if (!Array.isArray(resolved)) return [];
    return resolved.filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'));
  }
</script>

{#if node}
  {#if node.component === 'Stack'}
    {@const dir = str('direction', 'vertical')}
    <div class="a2ui-stack" class:horizontal={dir === 'horizontal'}>
      {#if str('heading')}
        <div class="a2ui-heading">{str('heading')}</div>
      {/if}
      {#if str('subheading')}
        <div class="a2ui-sub">{str('subheading')}</div>
      {/if}
      {#each childIds() as cid}
        <Self parsed={surface} componentId={cid} {itemScope} />
      {/each}
      {#if templateInfo()}
        {@const tpl = templateInfo()}
        {#if tpl}
          {#each templateItems() as row}
            <Self parsed={surface} componentId={tpl.componentId} itemScope={row} />
          {/each}
        {/if}
      {/if}
    </div>
  {:else if node.component === 'Notice'}
    <div class="a2ui-notice" data-tone={str('tone', 'info')}>
      <strong>{str('title')}</strong>
      {#if str('message')}<p>{str('message')}</p>{/if}
    </div>
  {:else if node.component === 'SkyDial'}
    <div class="a2ui-card">
      <div class="mono a2ui-kicker">{str('heroLabel', 'SKY')}</div>
      <div class="a2ui-hero">{str('heroDisplay')}</div>
      <div class="a2ui-sub">{str('heroCaption')}</div>
    </div>
  {:else if node.component === 'ThemeChips' || node.component === 'GenreCorridor' || node.component === 'TrackList' || node.component === 'AlmanacTimeline'}
    <div class="a2ui-group">
      {#each childIds() as cid}
        <Self parsed={surface} componentId={cid} {itemScope} />
      {/each}
      {#if templateInfo()}
        {@const tpl = templateInfo()}
        {#if tpl}
          {#each templateItems() as row}
            <Self parsed={surface} componentId={tpl.componentId} itemScope={row} />
          {/each}
        {/if}
      {/if}
    </div>
  {:else if node.component === 'ThemeChip' || node.component === 'GenreOption'}
    <span class="a2ui-chip mono">{str('name') || str('label') || str('id')}</span>
  {:else if node.component === 'TrackRow'}
    <div class="a2ui-row">
      <strong>{str('title')}</strong> — <span>{str('artist')}</span>
      {#if str('why')}<span class="a2ui-sub"> ({str('why')})</span>{/if}
    </div>
  {:else if node.component === 'RationaleCard'}
    <div class="a2ui-card">
      <strong>{str('headline')}</strong>
      <p>{str('body')}</p>
    </div>
  {:else if node.component === 'AlmanacEntry'}
    <div class="a2ui-row">
      <strong>{str('title')}</strong> · <span class="mono">{str('themeLabel') || str('themeId')}</span>
    </div>
  {:else if node.component === 'TelemetryInspector'}
    <div class="a2ui-card">
      <div class="mono a2ui-kicker">AI OBSERVABILITY TELEMETRY</div>
      {#if Array.isArray(val('trajectories'))}
        {@const rows = val('trajectories') as Array<Record<string, unknown>>}
        <div class="a2ui-sub mono">{rows.length} recent traces</div>
        {#each rows.slice(0, 20) as tr}
          <div class="a2ui-trace mono">
            <span>{String(tr.surface || 'api')}</span>
            <span>{String(tr.endpoint || '')}</span>
            <span>{String(tr.resolved_model || tr.requested_model || '')}</span>
            <span>{String(tr.latency_ms ?? '')}ms</span>
          </div>
        {/each}
      {:else}
        <div class="a2ui-sub mono">Telemetry envelope loaded ({surface.surfaceId}).</div>
      {/if}
    </div>
  {:else}
    <div class="a2ui-card mono">[{node.component}]</div>
  {/if}
{/if}

<style>
  .a2ui-stack {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .a2ui-stack.horizontal {
    flex-direction: row;
    flex-wrap: wrap;
  }
  .a2ui-heading {
    font-weight: 700;
    font-size: 14px;
  }
  .a2ui-sub {
    font-size: 12px;
    color: var(--ink-secondary);
  }
  .a2ui-notice,
  .a2ui-card {
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid var(--border-hairline);
    background: var(--bg-surface);
    font-size: 13px;
  }
  .a2ui-notice p,
  .a2ui-card p {
    margin: 4px 0 0;
    color: var(--ink-secondary);
  }
  .a2ui-kicker {
    font-size: 10.5px;
    color: var(--accent-sky);
  }
  .a2ui-hero {
    font-size: 18px;
    font-weight: 700;
  }
  .a2ui-group {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .a2ui-chip {
    padding: 4px 8px;
    border-radius: 99px;
    border: 1px solid var(--border-hairline);
    font-size: 11px;
  }
  .a2ui-row {
    width: 100%;
    padding: 6px 8px;
    border-bottom: 1px solid var(--border-hairline);
    font-size: 12.5px;
  }
  .a2ui-trace {
    display: grid;
    grid-template-columns: 76px 1fr 140px 64px;
    gap: 8px;
    padding: 5px 0;
    border-bottom: 1px solid var(--border-hairline);
    font-size: 11px;
  }
</style>
