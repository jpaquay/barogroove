// Pure Web Audio API procedural sky synthesizer + tactile barometer detent click.
// Strictly muted until the user explicitly toggles SKY AUDIO on (zero autoplay violation).

export const BAROMETRIC_THRESHOLDS_HPA = [-6, -3, 0, 3, 6] as const;
export const PRESSURE_TREND_KNEE_HPA = 5.0;

/** Invert backend ``tanh(delta / 5.0)`` into physical ΔhPa/6h. */
export function trendNormToHpa(trendNorm: number): number {
  if (!Number.isFinite(trendNorm)) return 0;
  const bounded = Math.max(-0.99, Math.min(0.99, trendNorm));
  return Math.atanh(bounded) * PRESSURE_TREND_KNEE_HPA;
}

/** Map physical ΔhPa/6h into normalized ``[-1, 1]`` using backend ``tanh(delta / 5.0)``. */
export function hpaToTrendNorm(hpa: number): number {
  if (!Number.isFinite(hpa)) return 0;
  return Math.tanh(hpa / PRESSURE_TREND_KNEE_HPA);
}

export function barometerDetentBucket(hpaDelta: number): number {
  if (!Number.isFinite(hpaDelta)) return 3;
  let bucket = 0;
  for (const t of BAROMETRIC_THRESHOLDS_HPA) {
    if (hpaDelta >= t) bucket += 1;
  }
  return bucket;
}

export class SkySynth {
  private ctx: AudioContext | null = null;
  private master: GainNode | null = null;
  private droneOsc1: OscillatorNode | null = null;
  private droneOsc2: OscillatorNode | null = null;
  private droneGain: GainNode | null = null;
  private windFilter: BiquadFilterNode | null = null;
  private windGain: GainNode | null = null;
  private rainFilter: BiquadFilterNode | null = null;
  private rainGain: GainNode | null = null;
  private enabled = false;

  get isEnabled(): boolean {
    return this.enabled;
  }

  private ensureGraph(): boolean {
    if (this.ctx) return true;
    const AudioCtx =
      typeof window !== 'undefined'
        ? (window.AudioContext ||
            (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext)
        : undefined;
    if (!AudioCtx) return false;

    const ctx = new AudioCtx();
    const master = ctx.createGain();
    master.gain.value = 0.0;
    master.connect(ctx.destination);

    // Warm harmonic fifth drone mapped to pressure trend + sun elevation
    const droneGain = ctx.createGain();
    droneGain.gain.value = 0.09;
    droneGain.connect(master);

    const osc1 = ctx.createOscillator();
    osc1.type = 'triangle';
    osc1.frequency.value = 110;
    const osc1LP = ctx.createBiquadFilter();
    osc1LP.type = 'lowpass';
    osc1LP.frequency.value = 320;
    osc1.connect(osc1LP);
    osc1LP.connect(droneGain);
    osc1.start();

    const osc2 = ctx.createOscillator();
    osc2.type = 'sine';
    osc2.frequency.value = 164.81;
    osc2.connect(droneGain);
    osc2.start();

    // Shared 2-second filtered noise buffer for wind & rain layers
    const len = ctx.sampleRate * 2;
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const data = buf.getChannelData(0);
    let last = 0;
    for (let i = 0; i < len; i += 1) {
      const white = Math.random() * 2 - 1;
      last = (last + 0.03 * white) / 1.03;
      data[i] = last * 2.8;
    }

    const windSrc = ctx.createBufferSource();
    windSrc.buffer = buf;
    windSrc.loop = true;
    const windFilter = ctx.createBiquadFilter();
    windFilter.type = 'bandpass';
    windFilter.frequency.value = 380;
    windFilter.Q.value = 2.2;
    const windGain = ctx.createGain();
    windGain.gain.value = 0.04;
    windSrc.connect(windFilter);
    windFilter.connect(windGain);
    windGain.connect(master);
    windSrc.start();

    const rainSrc = ctx.createBufferSource();
    rainSrc.buffer = buf;
    rainSrc.loop = true;
    const rainFilter = ctx.createBiquadFilter();
    rainFilter.type = 'highpass';
    rainFilter.frequency.value = 2400;
    const rainGain = ctx.createGain();
    rainGain.gain.value = 0.0;
    rainSrc.connect(rainFilter);
    rainFilter.connect(rainGain);
    rainGain.connect(master);
    rainSrc.start();

    this.ctx = ctx;
    this.master = master;
    this.droneOsc1 = osc1;
    this.droneOsc2 = osc2;
    this.droneGain = droneGain;
    this.windFilter = windFilter;
    this.windGain = windGain;
    this.rainFilter = rainFilter;
    this.rainGain = rainGain;
    return true;
  }

  async setEnabled(next: boolean, sky?: Record<string, number>): Promise<boolean> {
    if (!next) {
      this.enabled = false;
      if (this.ctx && this.master) {
        this.master.gain.setTargetAtTime(0.0, this.ctx.currentTime, 0.06);
      }
      return false;
    }
    if (!this.ensureGraph() || !this.ctx || !this.master) {
      this.enabled = false;
      return false;
    }
    if (this.ctx.state === 'suspended') {
      await this.ctx.resume().catch(() => {});
    }
    this.enabled = true;
    this.master.gain.setTargetAtTime(0.32, this.ctx.currentTime, 0.14);
    if (sky) this.updateSky(sky);
    return true;
  }

  updateSky(sky: Record<string, number>): void {
    if (!this.enabled || !this.ctx) return;
    const now = this.ctx.currentTime;
    const trend = Math.max(-1, Math.min(1, sky.pressure_trend_6h ?? 0));
    const sun = Math.max(-1, Math.min(1, sky.sun_elevation ?? 0));
    const gust = Math.max(0, Math.min(1, sky.gust_variance ?? 0.2));
    const precip = Math.max(0, Math.min(1, sky.precip_intensity ?? 0));

    // Falling barometer deepens the root pitch; rising lifts toward warm fifths
    const rootHz = 98 + (trend + 1) * 18 + Math.max(0, sun) * 14;
    const ratio = trend < -0.15 ? 1.4142 : 1.4983; // tritone tension vs pure fifth
    this.droneOsc1?.frequency.setTargetAtTime(rootHz, now, 0.12);
    this.droneOsc2?.frequency.setTargetAtTime(rootHz * ratio, now, 0.12);
    this.droneGain?.gain.setTargetAtTime(0.06 + Math.abs(trend) * 0.06, now, 0.15);

    this.windFilter?.frequency.setTargetAtTime(240 + gust * 780, now, 0.12);
    this.windGain?.gain.setTargetAtTime(0.02 + gust * 0.11, now, 0.15);

    this.rainFilter?.frequency.setTargetAtTime(1900 + (1 - precip) * 1800, now, 0.12);
    this.rainGain?.gain.setTargetAtTime(precip * 0.18, now, 0.12);
  }

  playDetentClick(bucketIndex: number): void {
    if (!this.enabled || !this.ctx || !this.master) return;
    const now = this.ctx.currentTime;
    const osc = this.ctx.createOscillator();
    const g = this.ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(520 + bucketIndex * 65, now);
    osc.frequency.exponentialRampToValueAtTime(220, now + 0.022);
    g.gain.setValueAtTime(0.18, now);
    g.gain.exponentialRampToValueAtTime(0.0001, now + 0.024);
    osc.connect(g);
    g.connect(this.master);
    osc.start(now);
    osc.stop(now + 0.026);
  }

  dispose(): void {
    this.enabled = false;
    try {
      this.ctx?.close();
    } catch {
      // ignore
    }
    this.ctx = null;
    this.master = null;
  }
}

export const skySynth = new SkySynth();
