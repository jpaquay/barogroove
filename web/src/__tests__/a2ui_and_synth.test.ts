import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import A2uiCardRenderer from '../components/a2ui/A2uiCardRenderer.svelte';
import { parseA2uiEnvelopes } from '../lib/a2ui/types';
import { barometerDetentBucket, hpaToTrendNorm, SkySynth, trendNormToHpa } from '../lib/audio/skySynth';
import { LOCALES, normalizeLocale } from '../lib/l10n';
import { resolveInitialRoute } from '../lib/stores.svelte';

describe('BAROGROOVE Web Studio unit gates', () => {
  it('computes exact barometer detent buckets across -6/-3/0/+3/+6 hPa', () => {
    expect(barometerDetentBucket(-7.5)).toBe(0);
    expect(barometerDetentBucket(-6.0)).toBe(1);
    expect(barometerDetentBucket(-3.0)).toBe(2);
    expect(barometerDetentBucket(0.0)).toBe(3);
    expect(barometerDetentBucket(3.5)).toBe(4);
    expect(barometerDetentBucket(6.0)).toBe(5);
    expect(barometerDetentBucket(Number.NaN)).toBe(3);
  });

  it('inverts backend tanh(delta / 5.0) pressure trend without drift', () => {
    const norm = hpaToTrendNorm(2.2);
    expect(trendNormToHpa(norm)).toBeCloseTo(2.2, 2);
    expect(trendNormToHpa(hpaToTrendNorm(-4.5))).toBeCloseTo(-4.5, 2);
  });

  it('keeps SkySynth muted by default and safe to dispose without Web Audio', async () => {
    const synth = new SkySynth();
    expect(synth.isEnabled).toBe(false);
    const active = await synth.setEnabled(true);
    expect(active).toBe(false); // jsdom has no AudioContext
    synth.updateSky({ pressure_trend_6h: -0.5 });
    synth.playDetentClick(2);
    synth.dispose();
  });

  it('resolves en/fr/nl localizations consistently', () => {
    expect(normalizeLocale('fr-BE')).toBe('fr');
    expect(normalizeLocale('nl-NL')).toBe('nl');
    expect(normalizeLocale('de')).toBe('en');
    expect(LOCALES.fr.teleport).toBe('TÉLÉPORTER');
    expect(LOCALES.nl.forgeBtn).toBe('SMEED SETLIST');
  });

  it('parses URL deep links for stage, almanac, ops, and falling scenario', () => {
    const r1 = resolveInitialRoute({
      pathname: '/',
      search: '?view=stage&scenario=falling&geocache=hosier_lane_melbourne',
    } as Location);
    expect(r1).toEqual({
      view: 'stage',
      scenario: 'front_collapse',
      geocacheId: 'hosier_lane_melbourne',
      openSettings: false,
    });

    const r2 = resolveInitialRoute({ pathname: '/ops', search: '' } as Location);
    expect(r2.view).toBe('ops');
  });

  it('renders A2UI v1.0 Stack + RationaleCard + TrackRow envelopes via path bindings', () => {
    const envelopes = [
      { createSurface: { surfaceId: 'advisor-card' } },
      {
        updateComponents: {
          surfaceId: 'advisor-card',
          components: [
            {
              id: 'root',
              component: 'Stack',
              heading: { literalString: 'Sky Advisory' },
              children: ['rat', 'trk'],
            },
            {
              id: 'rat',
              component: 'RationaleCard',
              headline: { path: '/meta/headline' },
              body: { path: '/meta/body' },
            },
            {
              id: 'trk',
              component: 'TrackRow',
              title: { literalString: 'Reckoner' },
              artist: { literalString: 'Radiohead' },
            },
          ],
        },
      },
      {
        updateDataModel: {
          surfaceId: 'advisor-card',
          path: '/meta',
          value: { headline: 'Storm Front 124 BPM', body: 'Dropping 6 hPa rapidly.' },
        },
      },
    ];

    const parsed = parseA2uiEnvelopes(envelopes);
    expect(parsed.surfaceId).toBe('advisor-card');

    render(A2uiCardRenderer, { props: { envelopes } });
    expect(screen.getByText('Sky Advisory')).toBeTruthy();
    expect(screen.getByText('Storm Front 124 BPM')).toBeTruthy();
    expect(screen.getByText('Reckoner')).toBeTruthy();
  });
});
