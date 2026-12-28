<script lang="ts">
  import { onMount } from 'svelte';

  let {
    sky,
    themeId = 'petrichor',
    palette = 'system',
  }: {
    sky: Record<string, number>;
    themeId?: string;
    palette?: string;
  } = $props();
  let canvasEl: HTMLCanvasElement | undefined = $state();

  const THEME_AURORA: Record<string, [string, string]> = {
    petrichor: ['rgba(0, 212, 170, 0.22)', 'rgba(14, 165, 233, 0.14)'],
    golden_hour: ['rgba(250, 204, 21, 0.22)', 'rgba(255, 107, 74, 0.13)'],
    nordic_fog: ['rgba(99, 102, 241, 0.22)', 'rgba(129, 140, 248, 0.12)'],
    storm_front: ['rgba(189, 0, 255, 0.20)', 'rgba(255, 61, 139, 0.12)'],
    heatwave_cruise: ['rgba(255, 107, 74, 0.22)', 'rgba(250, 204, 21, 0.13)'],
    blue_hour: ['rgba(71, 77, 255, 0.24)', 'rgba(56, 189, 248, 0.14)'],
    first_frost: ['rgba(6, 182, 212, 0.20)', 'rgba(165, 243, 252, 0.12)'],
    sirocco: ['rgba(244, 63, 94, 0.20)', 'rgba(251, 146, 60, 0.12)'],
  };

  onMount(() => {
    const canvas = canvasEl;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const motionQuery =
      typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-reduced-motion: reduce)')
        : null;
    let reduceMotion = Boolean(motionQuery?.matches);
    let raf = 0;
    let resizeRaf = 0;
    let t = 0;
    let viewW = window.innerWidth;
    let viewH = window.innerHeight;
    let currentDpr = Math.min(window.devicePixelRatio || 1, 2);

    // Offscreen aura cache avoids re-allocating 2 radial gradients + filling viewport every frame.
    let auraCanvas: HTMLCanvasElement | null = null;
    let auraCtx: CanvasRenderingContext2D | null = null;
    let auraKey = '';
    try {
      auraCanvas = document.createElement('canvas');
      auraCtx = auraCanvas.getContext('2d');
    } catch {
      auraCanvas = null;
      auraCtx = null;
    }

    const particles = Array.from({ length: 42 }, (_, i) => ({
      x: (i * 0.6180339887) % 1,
      y: (i * 0.3819660113) % 1,
      speed: 0.3 + (i % 5) * 0.16,
      len: 10 + (i % 7) * 4,
    }));

    function applySize() {
      if (!canvas || !ctx) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const nextW = window.innerWidth;
      const nextH = window.innerHeight;
      const pixelW = Math.floor(nextW * dpr);
      const pixelH = Math.floor(nextH * dpr);
      if (canvas.width !== pixelW || canvas.height !== pixelH || currentDpr !== dpr) {
        viewW = nextW;
        viewH = nextH;
        currentDpr = dpr;
        canvas.width = pixelW;
        canvas.height = pixelH;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        auraKey = '';
      }
    }

    function scheduleResize() {
      if (resizeRaf) return;
      resizeRaf = requestAnimationFrame(() => {
        resizeRaf = 0;
        applySize();
        if (reduceMotion) draw();
      });
    }

    applySize();
    window.addEventListener('resize', scheduleResize, { passive: true });
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => scheduleResize());
      ro.observe(canvas);
    }

    function ensureAuraCache(w: number, h: number, sun: number, golden: number): boolean {
      if (!auraCanvas || !auraCtx) return false;
      const nextKey = `${w}x${h}@${currentDpr}|${themeId}|${palette}|${sun.toFixed(2)}|${golden.toFixed(2)}`;
      if (nextKey === auraKey) return true;
      auraKey = nextKey;

      const pw = Math.max(1, Math.floor(w * currentDpr));
      const ph = Math.max(1, Math.floor(h * currentDpr));
      if (auraCanvas.width !== pw || auraCanvas.height !== ph) {
        auraCanvas.width = pw;
        auraCanvas.height = ph;
      }
      auraCtx.setTransform(currentDpr, 0, 0, currentDpr, 0, 0);
      auraCtx.clearRect(0, 0, w, h);

      const [c1, c2] = THEME_AURORA[themeId] ?? THEME_AURORA.petrichor;
      const auraA = auraCtx.createRadialGradient(
        w * (0.22 + golden * 0.32),
        h * (0.14 + (1 - Math.max(-0.5, sun)) * 0.18),
        16,
        w * 0.45,
        h * 0.32,
        Math.max(w, h) * 0.72
      );
      auraA.addColorStop(0, c1);
      auraA.addColorStop(0.55, c2);
      auraA.addColorStop(1, 'rgba(0, 0, 0, 0)');
      auraCtx.fillStyle = auraA;
      auraCtx.fillRect(0, 0, w, h);

      const auraB = auraCtx.createRadialGradient(
        w * 0.85,
        h * 0.78,
        12,
        w * 0.76,
        h * 0.72,
        Math.max(w, h) * 0.55
      );
      auraB.addColorStop(
        0,
        palette === 'volt'
          ? 'rgba(250, 204, 21, 0.14)'
          : palette === 'cyber'
            ? 'rgba(189, 0, 255, 0.16)'
            : 'rgba(71, 77, 255, 0.12)'
      );
      auraB.addColorStop(1, 'rgba(0, 0, 0, 0)');
      auraCtx.fillStyle = auraB;
      auraCtx.fillRect(0, 0, w, h);
      return true;
    }

    function draw() {
      if (!ctx || !canvas) return;
      const w = viewW;
      const h = viewH;
      ctx.clearRect(0, 0, w, h);

      const trend = sky.pressure_trend_6h ?? 0;
      const sun = sky.sun_elevation ?? 0.2;
      const golden = sky.golden_hour_proximity ?? 0;
      const gust = sky.gust_variance ?? 0.2;
      const cloud = sky.cloud_depth ?? 0.5;
      const precip = sky.precip_intensity ?? 0;

      if (ensureAuraCache(w, h, sun, golden) && auraCanvas) {
        ctx.drawImage(auraCanvas, 0, 0, w, h);
      } else {
        const [c1, c2] = THEME_AURORA[themeId] ?? THEME_AURORA.petrichor;
        const auraA = ctx.createRadialGradient(
          w * (0.22 + golden * 0.32),
          h * (0.14 + (1 - Math.max(-0.5, sun)) * 0.18),
          16,
          w * 0.45,
          h * 0.32,
          Math.max(w, h) * 0.72
        );
        auraA.addColorStop(0, c1);
        auraA.addColorStop(0.55, c2);
        auraA.addColorStop(1, 'rgba(0, 0, 0, 0)');
        ctx.fillStyle = auraA;
        ctx.fillRect(0, 0, w, h);
      }

      // Isobar contour lines driven by pressure trend + gust speed
      const lineCount = 6;
      const amp = 10 + Math.abs(trend) * 28 + gust * 14;
      ctx.lineWidth = 1;
      for (let i = 0; i < lineCount; i += 1) {
        const yBase = h * (0.18 + i * 0.12);
        ctx.strokeStyle =
          i % 2 === 0
            ? `rgba(0, 212, 170, ${0.08 + (1 - cloud * 0.4) * 0.05})`
            : `rgba(99, 102, 241, 0.08)`;
        ctx.beginPath();
        for (let x = 0; x <= w; x += 28) {
          const wave =
            Math.sin(x * 0.0045 + t * (0.45 + gust * 1.1) + i * 0.9) * amp +
            Math.cos(x * 0.002 - t * 0.3 + i) * (amp * 0.4);
          const py = yBase + wave + trend * 18 * (x / w - 0.5);
          if (x === 0) ctx.moveTo(x, py);
          else ctx.lineTo(x, py);
        }
        ctx.stroke();
      }

      // Rain / wind drift particles
      if (precip > 0.06 || gust > 0.25) {
        ctx.strokeStyle =
          precip > 0.15 ? 'rgba(0, 212, 170, 0.28)' : 'rgba(129, 140, 248, 0.18)';
        ctx.lineWidth = precip > 0.2 ? 1.3 : 1;
        for (const p of particles) {
          const px = ((p.x * w + t * (40 + gust * 160) * p.speed) % (w + 40)) - 20;
          const py = ((p.y * h + t * (30 + precip * 260) * p.speed) % (h + 40)) - 20;
          ctx.beginPath();
          ctx.moveTo(px, py);
          ctx.lineTo(px + 6 + gust * 16, py + (precip > 0.1 ? p.len : 1));
          ctx.stroke();
        }
      }

      if (!reduceMotion && !document.hidden) {
        t += 0.016;
        raf = requestAnimationFrame(draw);
      }
    }

    draw();

    const syncMotionAndVisibility = () => {
      cancelAnimationFrame(raf);
      raf = 0;
      if (!document.hidden && !reduceMotion) {
        raf = requestAnimationFrame(draw);
      } else if (reduceMotion) {
        draw();
      }
    };

    const onMotionChange = (ev: MediaQueryListEvent) => {
      reduceMotion = ev.matches;
      syncMotionAndVisibility();
    };

    document.addEventListener('visibilitychange', syncMotionAndVisibility);
    motionQuery?.addEventListener?.('change', onMotionChange);

    return () => {
      cancelAnimationFrame(raf);
      cancelAnimationFrame(resizeRaf);
      ro?.disconnect();
      window.removeEventListener('resize', scheduleResize);
      document.removeEventListener('visibilitychange', syncMotionAndVisibility);
      motionQuery?.removeEventListener?.('change', onMotionChange);
    };
  });
</script>

<canvas bind:this={canvasEl} class="sky-canvas" aria-hidden="true"></canvas>

<style>
  .sky-canvas {
    position: fixed;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 0;
  }
</style>
