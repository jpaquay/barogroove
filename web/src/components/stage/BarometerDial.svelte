<script lang="ts">
  import { bgStore } from '../../lib/stores.svelte';
  import {
    BAROMETRIC_THRESHOLDS_HPA,
    barometerDetentBucket,
    hpaToTrendNorm,
    trendNormToHpa,
  } from '../../lib/audio/skySynth';

  let dialSvg: SVGSVGElement | undefined = $state();
  let dragging = $state(false);
  let showTimed = $state(false);

  const isHydrating = $derived(!bgStore.sky && !bgStore.simResult && !bgStore.activeScenario);
  const trendNorm = $derived(bgStore.skySliders.pressure_trend_6h ?? 0);
  const hpaDelta = $derived(trendNormToHpa(trendNorm));
  const activeBucket = $derived(barometerDetentBucket(hpaDelta));

  const bpmDisplay = $derived.by(() => {
    if (isHydrating) return null;
    if (bgStore.simResult?.bpm) return Math.round(bgStore.simResult.bpm);
    const sonic = bgStore.playlist?.sonic_target;
    if (sonic?.tempo_bpm) return Math.round(sonic.tempo_bpm);
    return Math.round(92 + (trendNorm + 1) * 20);
  });

  const summaryText = $derived(
    isHydrating
      ? 'Syncing live Brussels barometric pressure…'
      : bgStore.simResult?.sky_summary ||
          bgStore.sky?.summary ||
          'Reading local barometric pressure derivative.'
  );

  // Align strictly with extract.py:summarise() thresholds (+/-0.25 normalized)
  const heroTone = $derived(
    trendNorm <= -0.25 ? 'FALLING' : trendNorm >= 0.25 ? 'RISING' : 'STEADY'
  );

  const isSimulatedMode = $derived(bgStore.isSimulated || Boolean(bgStore.activeScenario));

  const sourceLabel = $derived.by(() => {
    if (bgStore.activeScenario) return `Scenario (${bgStore.activeScenario.replaceAll('_', ' ')})`;
    if (bgStore.isSimulated) return 'What-If Simulator';
    const raw = (bgStore.sky?.source || 'weather').toLowerCase();
    if (raw.includes('google')) return 'Google Weather';
    if (raw.includes('open-meteo')) return 'Open-Meteo';
    if (raw.includes('fixture')) return 'Fixture Scenario';
    return bgStore.sky?.source || 'Weather Feed';
  });

  const observedAsOf = $derived.by(() => {
    const raw = bgStore.sky?.observed_at;
    if (!raw) return null;
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return raw;
    return `${d.toISOString().slice(0, 16).replace('T', ' ')} UTC`;
  });

  // Dial sweep from -135 deg (-1.0 norm) to +135 deg (+1.0 norm)
  const needleAngleDeg = $derived(Math.max(-135, Math.min(135, trendNorm * 135)));
  const needleTip = $derived(polarToCartesian(120, 114, 62, needleAngleDeg));

  function polarToCartesian(cx: number, cy: number, r: number, angleDeg: number) {
    const rad = ((angleDeg - 90) * Math.PI) / 180;
    return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
  }

  function updateFromPointer(clientX: number, clientY: number) {
    if (!dialSvg) return;
    const rect = dialSvg.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const angleRad = Math.atan2(clientY - cy, clientX - cx);
    let deg = (angleRad * 180) / Math.PI + 90;
    if (deg > 180) deg -= 360;
    const clampedDeg = Math.max(-135, Math.min(135, deg));
    bgStore.updatePressureTrend(clampedDeg / 135);
  }

  function onPointerDown(ev: PointerEvent) {
    if (ev.pointerType === 'touch') {
      const target = ev.target as Element | null;
      if (!target?.closest?.('.dial-knob-hit')) {
        return;
      }
    }
    dragging = true;
    (ev.currentTarget as Element).setPointerCapture(ev.pointerId);
    updateFromPointer(ev.clientX, ev.clientY);
  }

  function onPointerMove(ev: PointerEvent) {
    if (!dragging) return;
    updateFromPointer(ev.clientX, ev.clientY);
  }

  function onPointerUp(ev: PointerEvent) {
    if (!dragging) return;
    dragging = false;
    try {
      (ev.currentTarget as Element).releasePointerCapture(ev.pointerId);
    } catch {
      // ignore
    }
  }

  const dialValueText = $derived.by(() => {
    if (isHydrating) return 'Syncing Brussels barometric pressure';
    const sign = hpaDelta >= 0 ? '+' : '';
    const toneWord =
      heroTone === 'FALLING' ? 'falling' : heroTone === 'RISING' ? 'rising' : 'steady';
    return `${sign}${hpaDelta.toFixed(1)} hPa over 6 hours, ${toneWord}`;
  });

  function onDialKeyDown(e: KeyboardEvent) {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
      e.preventDefault();
      bgStore.updatePressureTrend(trendNorm - 0.1);
    } else if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
      e.preventDefault();
      bgStore.updatePressureTrend(trendNorm + 0.1);
    } else if (e.key === 'PageDown') {
      e.preventDefault();
      bgStore.updatePressureTrend(trendNorm - 0.25);
    } else if (e.key === 'PageUp') {
      e.preventDefault();
      bgStore.updatePressureTrend(trendNorm + 0.25);
    } else if (e.key === 'Home') {
      e.preventDefault();
      bgStore.updatePressureTrend(-1);
    } else if (e.key === 'End') {
      e.preventDefault();
      bgStore.updatePressureTrend(1);
    }
  }

  const bipolarMetrics = $derived([
    { label: 'P vs Norm', val: bgStore.skySliders.pressure_norm_deviation ?? 0, unit: 'σ' },
    { label: 'T vs Norm', val: bgStore.skySliders.temp_norm_deviation ?? 0, unit: 'σ' },
  ]);

  const unipolarMetrics = $derived([
    { label: 'Sun', val: Math.max(0, bgStore.skySliders.sun_elevation ?? 0) },
    { label: 'Golden', val: bgStore.skySliders.golden_hour_proximity ?? 0 },
    { label: 'Gust', val: bgStore.skySliders.gust_variance ?? 0 },
    { label: 'Cloud', val: bgStore.skySliders.cloud_depth ?? 0 },
    { label: 'Precip', val: bgStore.skySliders.precip_intensity ?? 0 },
  ]);

  const forecastPoints = $derived.by(() => {
    const pts = bgStore.forecast?.trajectory ?? [];
    if (pts.length < 2) return '';
    const minP = Math.min(...pts.map((p) => p.pressure_hpa));
    const maxP = Math.max(...pts.map((p) => p.pressure_hpa));
    const span = Math.max(0.5, maxP - minP);
    return pts
      .map((p, idx) => {
        const x = (idx / (pts.length - 1)) * 220;
        const y = 34 - ((p.pressure_hpa - minP) / span) * 26;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(' ');
  });
</script>

<section class="panel instrument-card" aria-label={bgStore.t.barometerSectionLabel}>
  <div class="card-head">
    <div class="head-left">
      <span
        class="led"
        aria-hidden="true"
        style:color={isHydrating
          ? 'var(--accent-secondary)'
          : heroTone === 'FALLING'
            ? 'var(--accent-orange)'
            : heroTone === 'RISING'
              ? 'var(--accent-sky)'
              : 'var(--accent-gold)'}
      ></span>
      <span class="mono tag">
        {isHydrating
          ? 'SYNCING LOCAL SKY · STAND BY'
          : isSimulatedMode
            ? `SIMULATED WHAT-IF · ${heroTone}`
            : `PAST 6H OBSERVED · ${heroTone}`}
      </span>
      {#if isHydrating}
        <span class="mono badge-stale">SYNCING</span>
      {:else if isSimulatedMode}
        <span class="mono badge-sim">SIMULATED</span>
      {:else if bgStore.sky?.stale}
        <span class="mono badge-stale">CACHED · SYNCING</span>
      {:else}
        <span class="mono badge-live">LIVE</span>
      {/if}
    </div>
    <span class="mono target-bpm">{bpmDisplay === null ? '— BPM TARGET' : `${bpmDisplay} BPM TARGET`}</span>
  </div>

  <div class="provenance-bar mono">
    <span>Source: <strong>{sourceLabel}</strong></span>
    {#if observedAsOf && !isSimulatedMode}
      <span>As of <strong>{observedAsOf}</strong></span>
    {/if}
    {#if bgStore.geocache?.local_time}
      <span>Local: {bgStore.geocache.local_time}</span>
    {/if}
    {#if isSimulatedMode}
      <button type="button" class="reset-live-btn" onclick={() => bgStore.resetToLiveSky()}>
        Reset to Live Sky ↺
      </button>
    {/if}
  </div>

  <div class="dial-stage">
    <svg
      bind:this={dialSvg}
      viewBox="0 0 240 218"
      class="dial-svg"
      role="slider"
      tabindex="0"
      aria-label={bgStore.t.barometerSliderLabel}
      aria-valuemin={-13.2}
      aria-valuemax={13.2}
      aria-valuenow={Number(hpaDelta.toFixed(1))}
      aria-valuetext={dialValueText}
      onpointerdown={onPointerDown}
      onpointermove={onPointerMove}
      onpointerup={onPointerUp}
      onkeydown={onDialKeyDown}
    >
      <defs>
        <linearGradient id="baroArcGrad" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#bd00ff" stop-opacity="0.72" />
          <stop offset="50%" stop-color="#00d4aa" stop-opacity="0.88" />
          <stop offset="100%" stop-color="#facc15" stop-opacity="0.85" />
        </linearGradient>
      </defs>
      <!-- Outer track arc -->
      <path
        d="M 42 158 A 88 88 0 1 1 198 158"
        fill="none"
        stroke="url(#baroArcGrad)"
        stroke-width="10"
        stroke-linecap="round"
        opacity="0.48"
      />
      <!-- Detent ticks at -6, -3, 0, +3, +6 hPa positioned via tanh scale -->
      {#each BAROMETRIC_THRESHOLDS_HPA as th, idx}
        {@const angle = hpaToTrendNorm(th) * 135}
        {@const p1 = polarToCartesian(120, 114, 78, angle)}
        {@const p2 = polarToCartesian(120, 114, 96, angle)}
        <line
          x1={p1.x}
          y1={p1.y}
          x2={p2.x}
          y2={p2.y}
          stroke={activeBucket === idx || activeBucket === idx + 1 ? 'var(--accent-orange)' : 'var(--border-strong)'}
          stroke-width={th === 0 ? '2.5' : '1.6'}
        />
      {/each}

      <!-- Needle + touch-friendly drag knob -->
      <line
        x1="120"
        y1="114"
        x2={needleTip.x}
        y2={needleTip.y}
        stroke="var(--accent-orange)"
        stroke-width="3.5"
        stroke-linecap="round"
        pointer-events="none"
      />
      <circle
        cx={needleTip.x}
        cy={needleTip.y}
        r="5.5"
        fill="var(--accent-orange)"
        stroke="var(--bg-elevated)"
        stroke-width="1.5"
        pointer-events="none"
      />
      <circle
        class="dial-knob-hit"
        cx={needleTip.x}
        cy={needleTip.y}
        r="26"
        fill="transparent"
      />
      <circle cx="120" cy="114" r="9" fill="var(--bg-elevated)" stroke="var(--accent-orange)" stroke-width="2.5" pointer-events="none" />

      <text x="120" y="186" text-anchor="middle" class="dial-readout">
        {isHydrating ? '— hPa/6h' : `${hpaDelta >= 0 ? '+' : ''}${hpaDelta.toFixed(1)} hPa/6h`}
      </text>
      <text x="120" y="204" text-anchor="middle" class="dial-sub">
        {isHydrating ? 'SYNCING BRUSSELS SKY' : 'DRAG KNOB OR SCRUB BELOW'}
      </text>
    </svg>

    <div class="dial-controls">
      <input
        type="range"
        min="-1"
        max="1"
        step="0.02"
        value={trendNorm}
        aria-label={bgStore.t.barometerScrubberLabel}
        class="scrubber"
        oninput={(e) => bgStore.updatePressureTrend(Number((e.target as HTMLInputElement).value))}
      />
      <p class="summary">{summaryText}</p>

      <!-- Flip the Barometer 1-tap scenarios -->
      <div class="scenario-row">
        <button
          type="button"
          class="chip-btn"
          class:active={bgStore.activeScenario === 'front_collapse'}
          aria-pressed={bgStore.activeScenario === 'front_collapse'}
          onclick={() => bgStore.applyScenario('front_collapse')}
        >
          {bgStore.t.flipFalling}
        </button>
        <button
          type="button"
          class="chip-btn"
          class:active={bgStore.activeScenario === 'ridge_building'}
          aria-pressed={bgStore.activeScenario === 'ridge_building'}
          onclick={() => bgStore.applyScenario('ridge_building')}
        >
          {bgStore.t.flipRising}
        </button>
        <button
          type="button"
          class="chip-btn"
          class:active={bgStore.activeScenario === 'flat_grey'}
          aria-pressed={bgStore.activeScenario === 'flat_grey'}
          onclick={() => bgStore.applyScenario('flat_grey')}
        >
          {bgStore.t.flipSteady}
        </button>
      </div>
    </div>
  </div>

  <!-- Secondary telemetry strip -->
  <div class="telemetry-grid">
    <div class="bipolar-col">
      {#each bipolarMetrics as m}
        <div class="meter-row">
          <span class="mono m-label">{m.label}</span>
          <div class="bipolar-track">
            <div class="bipolar-center"></div>
            <div
              class="bipolar-fill"
              style:left={m.val >= 0 ? '50%' : `${50 + Math.max(-50, m.val * 50)}%`}
              style:width={`${Math.min(50, Math.abs(m.val) * 50)}%`}
              style:background={m.val >= 0 ? 'var(--accent-gold)' : 'var(--accent-sky)'}
            ></div>
          </div>
          <span class="mono m-val">{m.val >= 0 ? '+' : ''}{m.val.toFixed(2)}{m.unit}</span>
        </div>
      {/each}
    </div>

    <div class="unipolar-col">
      {#each unipolarMetrics as u}
        <div class="mini-meter">
          <div class="mini-bar-wrap">
            <div class="mini-bar-fill" style:height={`${Math.round(u.val * 100)}%`}></div>
          </div>
          <span class="mono mini-lbl">{u.label}</span>
        </div>
      {/each}
    </div>
  </div>

  {#if isSimulatedMode}
    <div class="forecast-strip">
      <div>
        <span class="mono tag">NEXT 6H FORECAST</span>
        <span class="forecast-note">Paused in What-If mode while dial or scenario is active.</span>
      </div>
      <button type="button" class="chip-btn" onclick={() => bgStore.resetToLiveSky()}>
        Resume Live Sky
      </button>
    </div>
  {:else if forecastPoints}
    <div class="forecast-strip">
      <div>
        <span class="mono tag">NEXT 6H FORECAST (LIVE)</span>
        <span class="forecast-note">{bgStore.forecast?.note || ''}</span>
      </div>
      <svg viewBox="0 0 220 40" class="sparkline" role="img" aria-label="6-hour pressure trajectory">
        <polyline fill="none" stroke="var(--accent-sky)" stroke-width="2" points={forecastPoints} />
      </svg>
    </div>
  {/if}

  <div class="timed-disclosure">
    <button
      type="button"
      class="link-toggle mono"
      aria-expanded={showTimed}
      aria-controls="timed-set-controls"
      onclick={() => (showTimed = !showTimed)}
    >
      <span aria-hidden="true">{showTimed ? '▾' : '▸'}</span> {bgStore.t.timedSet}
      {#if bgStore.durationMin}
        ({bgStore.durationMin}m{bgStore.frontEtaMin !== null ? ` · peak +${bgStore.frontEtaMin}m` : ''})
      {/if}
    </button>
    {#if showTimed}
      <div id="timed-set-controls" class="timed-controls">
        <label class="mono">
          DURATION ({bgStore.durationMin ?? 'AUTO'}m)
          <input
            type="range"
            min="15"
            max="180"
            step="15"
            value={bgStore.durationMin ?? 60}
            oninput={(e) => (bgStore.durationMin = Number((e.target as HTMLInputElement).value))}
          />
        </label>
        <label class="mono">
          PEAK ETA (+{bgStore.frontEtaMin ?? 30}m)
          <input
            type="range"
            min="0"
            max="180"
            step="10"
            value={bgStore.frontEtaMin ?? 30}
            oninput={(e) => (bgStore.frontEtaMin = Number((e.target as HTMLInputElement).value))}
          />
        </label>
        <button
          type="button"
          class="chip-btn"
          onclick={() => {
            bgStore.durationMin = null;
            bgStore.frontEtaMin = null;
          }}
        >
          Reset Auto
        </button>
      </div>
    {/if}
  </div>
</section>

<style>
  .instrument-card {
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .head-left {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .tag {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--ink-secondary);
  }
  .target-bpm {
    font-size: 12px;
    font-weight: 700;
    color: var(--accent-sky);
  }
  .badge-stale {
    font-size: 10px;
    padding: 2px 6px;
    border-radius: 4px;
    background: var(--accent-gold-soft);
    color: var(--accent-gold);
  }
  .badge-live {
    font-size: 10px;
    padding: 2px 6px;
    border-radius: 4px;
    background: var(--accent-sky-soft);
    color: var(--accent-sky);
  }
  .badge-sim {
    font-size: 10px;
    padding: 2px 6px;
    border-radius: 4px;
    background: var(--accent-orange-soft);
    color: var(--accent-orange);
  }
  .provenance-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 14px;
    font-size: 10.5px;
    color: var(--ink-secondary);
    padding: 6px 10px;
    border-radius: var(--radius-module);
    background: var(--bg-sunken);
  }
  .reset-live-btn {
    margin-left: auto;
    border: 1px solid var(--accent-sky);
    background: var(--accent-sky-soft);
    color: var(--ink-primary);
    border-radius: var(--radius-pill);
    padding: 2px 8px;
    font-family: var(--font-mono);
    font-size: 10px;
    font-weight: 700;
    cursor: pointer;
  }
  .dial-stage {
    display: grid;
    grid-template-columns: 220px 1fr;
    gap: 16px;
    align-items: center;
  }
  @media (max-width: 680px) {
    .dial-stage {
      grid-template-columns: 1fr;
    }
  }
  .dial-svg {
    width: 100%;
    max-width: 220px;
    margin: 0 auto;
    cursor: grab;
    touch-action: pan-y;
    user-select: none;
  }
  .dial-knob-hit {
    touch-action: none;
    cursor: grab;
  }
  .dial-svg:active {
    cursor: grabbing;
  }
  .dial-readout {
    fill: var(--ink-primary);
    font-family: var(--font-mono);
    font-size: 17px;
    font-weight: 700;
  }
  .dial-sub {
    fill: var(--ink-muted);
    font-family: var(--font-mono);
    font-size: 8.5px;
    letter-spacing: 0.08em;
  }
  .dial-controls {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .scrubber {
    width: 100%;
    min-height: 28px;
    accent-color: var(--accent-orange);
    cursor: pointer;
  }
  .summary {
    margin: 0;
    font-size: 14px;
    color: var(--ink-primary);
  }
  .scenario-row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .chip-btn {
    border: 1px solid var(--border-input);
    background: var(--bg-surface);
    color: var(--ink-secondary);
    border-radius: var(--radius-pill);
    min-height: 30px;
    padding: 6px 11px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .chip-btn.active,
  .chip-btn:hover {
    border-color: var(--accent-orange);
    color: var(--ink-primary);
    background: var(--accent-orange-soft);
  }
  .telemetry-grid {
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 16px;
    padding-top: 10px;
    border-top: 1px solid var(--border-hairline);
  }
  @media (max-width: 600px) {
    .telemetry-grid {
      grid-template-columns: 1fr;
    }
  }
  .bipolar-col {
    display: flex;
    flex-direction: column;
    gap: 8px;
    justify-content: center;
  }
  .meter-row {
    display: grid;
    grid-template-columns: 72px 1fr 56px;
    align-items: center;
    gap: 8px;
    font-size: 11px;
  }
  .m-label {
    color: var(--ink-secondary);
  }
  .m-val {
    text-align: right;
    color: var(--ink-primary);
  }
  .bipolar-track {
    position: relative;
    height: 8px;
    border-radius: 99px;
    background: var(--bg-sunken);
    overflow: hidden;
  }
  .bipolar-center {
    position: absolute;
    left: 50%;
    top: 0;
    bottom: 0;
    width: 1px;
    background: var(--border-strong);
  }
  .bipolar-fill {
    position: absolute;
    top: 0;
    bottom: 0;
    border-radius: 99px;
  }
  .unipolar-col {
    display: flex;
    gap: 10px;
    align-items: flex-end;
  }
  .mini-meter {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
  }
  .mini-bar-wrap {
    width: 10px;
    height: 36px;
    border-radius: 4px;
    background: var(--bg-sunken);
    display: flex;
    align-items: flex-end;
    overflow: hidden;
  }
  .mini-bar-fill {
    width: 100%;
    background: var(--accent-sky);
  }
  .mini-lbl {
    font-size: 9.5px;
    color: var(--ink-muted);
  }
  .forecast-strip {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 8px 10px;
    background: var(--bg-sunken);
    border-radius: var(--radius-module);
  }
  .forecast-note {
    display: block;
    font-size: 12px;
    color: var(--ink-secondary);
  }
  .sparkline {
    width: 140px;
    height: 34px;
    flex-shrink: 0;
  }
  .timed-disclosure {
    border-top: 1px solid var(--border-hairline);
    padding-top: 8px;
  }
  .link-toggle {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 28px;
    background: none;
    border: none;
    padding: 4px 2px;
    color: var(--ink-secondary);
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
  }
  .timed-controls {
    margin-top: 8px;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    font-size: 11px;
    color: var(--ink-secondary);
  }
  .timed-controls label {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
</style>
