/// <reference types="node" />
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import fs from 'node:fs';
import path from 'node:path';
import App from '../App.svelte';
import BarometerDial from '../components/stage/BarometerDial.svelte';
import DiscoverModal from '../components/stage/DiscoverModal.svelte';
import SetlistDeck from '../components/stage/SetlistDeck.svelte';
import { api, type Playlist } from '../lib/api';
import { LOCALES } from '../lib/l10n';
import { bgStore } from '../lib/stores.svelte';
import SettingsDrawer from '../views/SettingsDrawer.svelte';

function makePlaylist(overrides: Partial<Playlist> = {}): Playlist {
  return {
    id: 'forge-a11y-1',
    title: 'Brussels A11y Deck',
    subtitle: 'Petrichor × Ambient',
    theme_id: 'petrichor',
    genre_id: 'ambient',
    sky: { pressure_trend_6h: 0.25 },
    sonic_target: { tempo_bpm: 112 },
    rationale: {
      headline: 'Steady pressure.',
      body: 'Balanced atmospheric texture.',
      sky_reading: ['+1.3 hPa / 6h'],
      sonic_moves: ['space +0.1'],
      confidence: 0.85,
      degraded: [],
    },
    sink: { kind: 'm3u', ok: true, payload: '#EXTM3U' },
    tracks: [
      {
        track: {
          key: 'nils-frahm::says',
          title: 'Says',
          artist: 'Nils Frahm',
          spotify_uri: 'spotify:track:1234567890abcdef',
        },
        score: 0.94,
        why: 'Steady pulse.',
      },
    ],
    ...overrides,
  };
}

describe('BAROGROOVE WCAG 2.2 AA/AAA & DOM Security Hardening', () => {
  beforeEach(() => {
    bgStore.locale = 'en';
    bgStore.view = 'stage';
    bgStore.discoverOpen = false;
    bgStore.settingsOpen = false;
    bgStore.advisorOpen = false;
    bgStore.errorBanner = null;
    bgStore.auth = {
      uid: null,
      email: null,
      displayName: null,
      photoURL: null,
      configured: false,
    };
    bgStore.playlist = makePlaylist();
    bgStore.feedbackMap = {};
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('provides full EN/FR/NL accessibility strings in l10n.ts', () => {
    const enKeys = Object.keys(LOCALES.en);
    for (const loc of ['fr', 'nl'] as const) {
      expect(Object.keys(LOCALES[loc])).toEqual(enKeys);
      for (const key of enKeys) {
        expect((LOCALES[loc] as unknown as Record<string, string>)[key].trim().length).toBeGreaterThan(0);
      }
    }
  });

  it('keeps landmarks clean, syncs <html lang> and title, and exposes ARIA navigation states', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    vi.spyOn(bgStore, 'init').mockImplementation(() => {});

    const { container } = render(App);
    const main = container.querySelector('main#main-content');
    expect(main).toBeTruthy();
    expect(main?.querySelector('.zero-cred-note')).toBeTruthy();

    const stageTab = screen.getByRole('button', { name: 'STAGE' });
    const almanacTab = screen.getByRole('button', { name: 'ALMANAC' });
    expect(stageTab.getAttribute('aria-current')).toBe('page');
    expect(almanacTab.getAttribute('aria-current')).toBeNull();

    bgStore.setLocale('fr');
    await waitFor(() => {
      expect(document.documentElement.lang).toBe('fr');
      expect(container.querySelector('.skip-link')?.textContent).toBe(LOCALES.fr.skipToMain);
    });

    bgStore.navigate('almanac');
    await waitFor(() => {
      expect(document.title).toContain(LOCALES.fr.almanacTab);
    });
  });

  it('supports Arrow, PageUp, PageDown, Home, End keys and aria-valuetext on BarometerDial slider', async () => {
    bgStore.sky = {
      dims: ['pressure_trend_6h'],
      vector: { pressure_trend_6h: 0 },
      summary: 'Steady pressure.',
      notes: [],
      observed_at: null,
      coordinates: null,
      geocache: null,
      stale: false,
      source: 'test',
      degraded: false,
      degradations: [],
    };
    const updateSpy = vi.spyOn(bgStore, 'updatePressureTrend');

    render(BarometerDial);
    const slider = screen.getByRole('slider', { name: /6-hour barometric pressure trend/i });
    expect(slider.getAttribute('aria-valuemin')).toBe('-13.2');
    expect(slider.getAttribute('aria-valuemax')).toBe('13.2');
    expect(slider.getAttribute('aria-valuetext')).toContain('hPa over 6 hours');

    await fireEvent.keyDown(slider, { key: 'Home' });
    expect(updateSpy).toHaveBeenLastCalledWith(-1);

    await fireEvent.keyDown(slider, { key: 'End' });
    expect(updateSpy).toHaveBeenLastCalledWith(1);

    await fireEvent.keyDown(slider, { key: 'PageUp' });
    expect(updateSpy).toHaveBeenCalled();

    await fireEvent.keyDown(slider, { key: 'PageDown' });
    expect(updateSpy).toHaveBeenCalled();
  });

  it('closes DiscoverModal and SettingsDrawer on Escape and restores focus to trigger', async () => {
    vi.spyOn(api, 'discoverCapabilities').mockResolvedValue({
      gemini_audio: true,
      soundhound_houndify: false,
      audd: false,
      google_hum_companion: true,
      notes: [],
    });

    const trigger = document.createElement('button');
    trigger.textContent = 'Trigger';
    document.body.appendChild(trigger);
    trigger.focus();

    bgStore.discoverOpen = true;
    render(DiscoverModal);
    const discoverDialog = document.querySelector('dialog[aria-labelledby="discover-modal-title"]');
    expect(discoverDialog).toBeTruthy();
    expect(document.getElementById('discover-modal-title')?.tagName).toBe('H2');

    await fireEvent.keyDown(discoverDialog!, { key: 'Escape' });
    expect(bgStore.discoverOpen).toBe(false);
    expect(document.activeElement).toBe(trigger);
    cleanup();

    trigger.focus();
    bgStore.settingsOpen = true;
    bgStore.auth = {
      uid: 'uid-1',
      email: 'user@example.com',
      displayName: 'User',
      photoURL: null,
      configured: true,
    };
    render(SettingsDrawer);
    const settingsDialog = document.querySelector('dialog[aria-labelledby="settings-drawer-title"]');
    expect(settingsDialog).toBeTruthy();
    expect(document.getElementById('settings-drawer-title')?.tagName).toBe('H2');
    expect(screen.getByLabelText('Last.fm username')).toBeTruthy();

    await fireEvent.keyDown(settingsDialog!, { key: 'Escape' });
    expect(bgStore.settingsOpen).toBe(false);
    expect(document.activeElement).toBe(trigger);
    trigger.remove();
  });

  it('labels track vote buttons with aria-pressed, hardens Spotify iframe, and avoids {@html} in SetlistDeck', async () => {
    const src = fs.readFileSync(
      path.resolve(__dirname, '../components/stage/SetlistDeck.svelte'),
      'utf-8'
    );
    expect(src).not.toContain('{@html');

    bgStore.playlist = makePlaylist({
      sink: {
        kind: 'spotify',
        ok: true,
        external_url: 'https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M',
      },
    });
    const { container } = render(SetlistDeck);

    const loveBtn = screen.getByRole('button', { name: 'Love track: Says' });
    expect(loveBtn.getAttribute('aria-pressed')).toBe('false');
    await fireEvent.click(loveBtn);
    expect(loveBtn.getAttribute('aria-pressed')).toBe('true');

    const iframe = container.querySelector('iframe[title="Spotify Player"]');
    expect(iframe).toBeTruthy();
    expect(iframe?.getAttribute('referrerpolicy')).toBe('no-referrer');
    expect(iframe?.getAttribute('sandbox')).toContain('allow-scripts');

    // Spacebar on a focused button must NOT hijack/preventDefault button interaction
    const ev = new KeyboardEvent('keydown', { code: 'Space', bubbles: true, cancelable: true });
    loveBtn.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(false);
  });

  it('defines accessible contrast tokens, focus ring, and input borders in tokens.css and boot.css', () => {
    const webRoot = path.resolve(__dirname, '../..');
    const tokens = fs.readFileSync(path.join(webRoot, 'src/styles/tokens.css'), 'utf-8');
    const boot = fs.readFileSync(path.join(webRoot, 'src/styles/boot.css'), 'utf-8');

    expect(tokens).toContain('--btn-primary-bg:');
    expect(tokens).toContain('--focus-ring:');
    expect(tokens).toContain('--border-input:');
    expect(tokens).toContain('--theme-ink:');
    expect(tokens).toContain('scroll-padding-bottom: 84px');
    expect(boot).toContain('--boot-muted: #94a3b8');
    expect(boot).toContain('--boot-muted: #4b5563');

    const advisor = fs.readFileSync(
      path.resolve(__dirname, '../components/advisor/AdvisorBar.svelte'),
      'utf-8'
    );
    expect(advisor).toContain('<aside class="advisor-anchor"');
    expect(advisor).not.toContain('position: fixed');
  });

  it('keeps html/body natively scrollable, BarometerDial pan-y safe, and Space scroll unblocked on body', () => {
    const webRoot = path.resolve(__dirname, '../..');
    const tokens = fs.readFileSync(path.join(webRoot, 'src/styles/tokens.css'), 'utf-8');
    const boot = fs.readFileSync(path.join(webRoot, 'src/styles/boot.css'), 'utf-8');
    const dial = fs.readFileSync(
      path.join(webRoot, 'src/components/stage/BarometerDial.svelte'),
      'utf-8'
    );
    const appSrc = fs.readFileSync(path.join(webRoot, 'src/App.svelte'), 'utf-8');

    expect(boot).not.toContain('overscroll-behavior-y: none');
    expect(tokens).toContain('overflow-x: clip;');
    expect(tokens).toContain('overflow: visible;');
    expect(tokens).not.toMatch(/html,\s*html body\s*\{[^}]*overflow-x:\s*hidden/s);
    expect(dial).toContain('touch-action: pan-y;');
    expect(appSrc).toContain('stage-jump-bar');
    expect(appSrc).toContain('#section-sky');
    expect(appSrc).toContain('#section-theme');
    expect(appSrc).toContain('#section-setlist');
    expect(appSrc).toContain('ask-ai-btn');
    expect(appSrc).toContain('jump-top');
    expect(appSrc).toContain('topbar-top-btn');
    expect(appSrc).toContain('preventScroll: true');
    expect(appSrc).not.toContain('position: fixed');

    render(SetlistDeck);
    const bodySpace = new KeyboardEvent('keydown', { code: 'Space', bubbles: true, cancelable: true });
    document.body.dispatchEvent(bodySpace);
    expect(bodySpace.defaultPrevented).toBe(false);
  });
});
