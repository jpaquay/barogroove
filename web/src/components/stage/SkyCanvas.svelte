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

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let raf = 0;
    let t = 0;

    const particles = Array.from({ length: 42 }, (_, i) => ({
      x: (i * 0.6180339887) % 1,
      y: (i * 0.3819660113) % 1,
      speed: 0.3 + (i % 5) * 0.16,
      len: 10 + (i % 7) * 4,
    }));

    function resize() {
      if (!canvas) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.floor(window.innerWidth * dpr);
      canvas.height = Math.floor(window.innerHeight * dpr);
      ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    resize();
    window.addEventListener('resize', resize);

    function draw() {
      if (!ctx || !canvas) return;
      const w = window.innerWidth;
      const h = window.innerHeight;
      ctx.clearRect(0, 0, w, h);

      const trend = sky.pressure_trend_6h ?? 0;
      const sun = sky.sun_elevation ?? 0.2;
      const golden = sky.golden_hour_proximity ?? 0;
      const gust = sky.gust_variance ?? 0.2;
      const cloud = sky.cloud_depth ?? 0.5;
      const precip = sky.precip_intensity ?? 0;
      const [c1, c2] = THEME_AURORA[themeId] ?? THEME_AURORA.petrichor;

      // Dual-radial chromatic atmospheric aura inspired by agentic-platform Helium/Volt meshes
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

      const auraB = ctx.createRadialGradient(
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
      ctx.fillStyle = auraB;
      ctx.fillRect(0, 0, w, h);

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

    const onVisibility = () => {
      if (!document.hidden && !reduceMotion) {
        cancelAnimationFrame(raf);
        raf = requestAnimationFrame(draw);
      } else {
        cancelAnimationFrame(raf);
      }
    };
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', resize);
      document.removeEventListener('visibilitychange', onVisibility);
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
