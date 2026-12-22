<script lang="ts">
  import { onMount } from 'svelte';

  let { sky }: { sky: Record<string, number> } = $props();
  let canvasEl: HTMLCanvasElement | undefined = $state();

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

      // Subtle atmospheric aura behind hardware studio
      const aura = ctx.createRadialGradient(
        w * (0.25 + golden * 0.35),
        h * (0.18 + (1 - Math.max(-0.5, sun)) * 0.2),
        20,
        w * 0.5,
        h * 0.35,
        Math.max(w, h) * 0.78
      );
      if (golden > 0.35) {
        aura.addColorStop(0, 'rgba(245, 158, 11, 0.18)');
        aura.addColorStop(0.5, 'rgba(255, 92, 28, 0.08)');
      } else if (trend < -0.2 || precip > 0.35) {
        aura.addColorStop(0, 'rgba(14, 165, 233, 0.16)');
        aura.addColorStop(0.5, 'rgba(30, 58, 138, 0.10)');
      } else {
        aura.addColorStop(0, 'rgba(56, 189, 248, 0.12)');
        aura.addColorStop(0.5, 'rgba(15, 23, 42, 0.04)');
      }
      aura.addColorStop(1, 'rgba(0, 0, 0, 0)');
      ctx.fillStyle = aura;
      ctx.fillRect(0, 0, w, h);

      // Isobar contour lines driven by pressure trend + gust speed
      const lineCount = 6;
      const amp = 10 + Math.abs(trend) * 28 + gust * 14;
      ctx.lineWidth = 1;
      for (let i = 0; i < lineCount; i += 1) {
        const yBase = h * (0.18 + i * 0.12);
        ctx.strokeStyle =
          i % 2 === 0
            ? `rgba(14, 165, 233, ${0.07 + (1 - cloud * 0.4) * 0.04})`
            : `rgba(148, 163, 184, 0.06)`;
        ctx.beginPath();
        for (let x = 0; x <= w; x += 28) {
          const wave =
            Math.sin(x * 0.0045 + t * (0.45 + gust * 1.1) + i * 0.9) * amp +
            Math.cos(x * 0.002 - t * 0.3 + i) * (amp * 0.4);
          const py = yBase + wave + trend * 18 * ((x / w) - 0.5);
          if (x === 0) ctx.moveTo(x, py);
          else ctx.lineTo(x, py);
        }
        ctx.stroke();
      }

      // Rain / wind drift particles
      if (precip > 0.06 || gust > 0.25) {
        ctx.strokeStyle =
          precip > 0.15 ? 'rgba(56, 189, 248, 0.24)' : 'rgba(148, 163, 184, 0.15)';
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
