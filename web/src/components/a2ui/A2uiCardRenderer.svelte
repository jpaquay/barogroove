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

  function propRaw(prop: string): unknown {
    if (!node) return undefined;
    const nested = node.properties as Record<string, unknown> | undefined;
    const compProps = node.componentProperties as Record<string, unknown> | undefined;
    if (prop in node && node[prop] !== undefined) return node[prop];
    if (nested && prop in nested && nested[prop] !== undefined) return nested[prop];
    if (compProps && prop in compProps && compProps[prop] !== undefined) return compProps[prop];
    return undefined;
  }

  function val(prop: string): unknown {
    return resolveA2uiValue(propRaw(prop), surface.dataModel, itemScope);
  }

  function str(prop: string, fallback = ''): string {
    const v = val(prop);
    return typeof v === 'string' ? v : v != null ? String(v) : fallback;
  }

  function num(prop: string): number | null {
    const v = val(prop);
    return typeof v === 'number' && Number.isFinite(v) ? v : null;
  }

  function childIds(): string[] {
    if (!node) return [];
    const raw =
      propRaw('children') ??
      propRaw('spokes') ??
      propRaw('items') ??
      propRaw('tracks') ??
      propRaw('entries');
    if (Array.isArray(raw)) {
      return raw.filter((c): c is string => typeof c === 'string');
    }
    return [];
  }

  function templateInfo(): { componentId: string; path: string } | null {
    if (!node) return null;
    for (const key of ['children', 'spokes', 'items', 'tracks', 'entries']) {
      const raw = propRaw(key);
      if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
        const obj = raw as Record<string, unknown>;
        const binding =
          typeof obj.path === 'string'
            ? obj.path
            : typeof obj.dataBinding === 'string'
              ? obj.dataBinding
              : null;
        if (typeof obj.componentId === 'string' && binding) {
          return { componentId: obj.componentId, path: binding };
        }
      }
    }
    return null;
  }

  function telemetryRows(): Array<Record<string, unknown>> | null {
    if (!node) return null;
    const nested = node.properties as Record<string, unknown> | undefined;
    const candidates: unknown[] = [
      val('items'),
      val('trajectories'),
      nested ? resolveA2uiValue(nested.entries, surface.dataModel, itemScope) : undefined,
      val('entries'),
    ];
    for (const cand of candidates) {
      if (Array.isArray(cand)) {
        return cand.filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'));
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
  {#if node.component === 'Stack' || node.component === 'Column' || node.component === 'Row'}
    {@const dir = str('direction', node.component === 'Row' ? 'horizontal' : 'vertical')}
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
    {@const rows = telemetryRows()}
    {@const totalCalls = num('totalAiCalls')}
    {@const totalTokens = num('totalTokens')}
    {@const activeSessions = num('activeSessions')}
    {@const storedMemories = num('storedMemories')}
    {@const avgLatency = num('avgLatencyMs')}
    <div class="a2ui-card">
      <div class="mono a2ui-kicker">{str('title', 'AI OBSERVABILITY TELEMETRY')}</div>
      {#if str('subtitle')}
        <div class="a2ui-sub">{str('subtitle')}</div>
      {/if}
      {#if totalCalls !== null || totalTokens !== null || avgLatency !== null}
        <div class="a2ui-telemetry-stats mono">
          {#if totalCalls !== null}<span>{totalCalls} calls</span>{/if}
          {#if totalTokens !== null}<span>{totalTokens.toLocaleString()} tokens</span>{/if}
          {#if activeSessions !== null}<span>{activeSessions} sessions</span>{/if}
          {#if storedMemories !== null}<span>{storedMemories} memories</span>{/if}
          {#if avgLatency !== null}<span>avg {avgLatency.toFixed(1)}ms</span>{/if}
        </div>
      {/if}
      {#if rows !== null}
        <div class="a2ui-sub mono">{rows.length} recent traces</div>
        {#each rows.slice(0, 20) as tr}
          {@const latency = tr.latencyMs ?? tr.latency_ms}
          <div class="a2ui-trace mono">
            <span>{String(tr.surface || 'api')}</span>
            <span>{String(tr.endpoint || '')}</span>
            <span>{String(tr.executionPath || tr.resolved_model || tr.requested_model || '')}</span>
            <span>{typeof latency === 'number' ? `${latency.toFixed(1)}ms` : String(latency ?? '')}</span>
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
  .a2ui-telemetry-stats {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    padding: 6px 0;
    font-size: 11px;
    color: var(--accent-sky);
  }
  .a2ui-trace {
    display: grid;
    grid-template-columns: 76px 1fr 160px 72px;
    gap: 8px;
    padding: 5px 0;
    border-bottom: 1px solid var(--border-hairline);
    font-size: 11px;
  }
</style>
