import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { api, getSpotifyScopeState, type PairStatusResponse } from '../lib/api';
import { bgStore, resolveInitialRoute } from '../lib/stores.svelte';
import SettingsDrawer from '../views/SettingsDrawer.svelte';

const MISSING_PLAYBACK_SCOPES = ['user-read-playback-state', 'user-modify-playback-state'];

function makeLocation(search: string, pathname = '/'): Location {
  return { pathname, search } as Location;
}

describe('Spotify scope state & one-click re-pair', () => {
  beforeEach(() => {
    bgStore.auth = {
      uid: 'uid-alice',
      email: 'alice@example.com',
      displayName: 'Alice',
      photoURL: null,
      configured: true,
    };
    bgStore.pairStatus = null;
    bgStore.settingsOpen = true;
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('derives Spotify scope state from top-level summary and falls back to providers[]', () => {
    const fromSummary: PairStatusResponse = {
      user_id: 'uid-alice',
      signed_in: true,
      spotify: {
        connected: true,
        paired: true,
        account: 'alice',
        scopes_ok: false,
        missing_scopes: MISSING_PLAYBACK_SCOPES,
        detail: 'Paired, but missing newer permissions.',
      },
      lastfm: { connected: false, paired: false, account: null },
    };
    expect(getSpotifyScopeState(fromSummary)).toEqual({
      connected: true,
      scopesOk: false,
      missingScopes: MISSING_PLAYBACK_SCOPES,
      needsRepair: true,
      detail: 'Paired, but missing newer permissions.',
    });

    const fromProvidersFallback: PairStatusResponse = {
      user_id: 'uid-alice',
      signed_in: true,
      providers: [
        {
          provider: 'spotify',
          paired: true,
          scopes_ok: false,
          missing_scopes: MISSING_PLAYBACK_SCOPES,
          detail: 'Missing scopes on legacy payload.',
        },
      ],
      spotify: { connected: true, paired: true, account: 'alice' },
      lastfm: { connected: false, paired: false, account: null },
    };
    expect(getSpotifyScopeState(fromProvidersFallback)).toEqual({
      connected: true,
      scopesOk: false,
      missingScopes: MISSING_PLAYBACK_SCOPES,
      needsRepair: true,
      detail: 'Missing scopes on legacy payload.',
    });
  });

  it('opens settings drawer when route carries ?repair=spotify, ?setup=1, or ?paired=spotify', () => {
    expect(resolveInitialRoute(makeLocation('?repair=spotify')).openSettings).toBe(true);
    expect(resolveInitialRoute(makeLocation('?setup=1')).openSettings).toBe(true);
    expect(resolveInitialRoute(makeLocation('?paired=spotify')).openSettings).toBe(true);
    expect(resolveInitialRoute(makeLocation('')).openSettings).toBe(false);
    expect(resolveInitialRoute(makeLocation('?repair=spotify', '/ops')).openSettings).toBe(true);
  });

  it('renders Re-pair scopes CTA, starts forced-dialog OAuth without return_to, and clears warning on focus refresh', async () => {
    bgStore.pairStatus = {
      user_id: 'uid-alice',
      signed_in: true,
      spotify: {
        connected: true,
        paired: true,
        account: 'alice',
        scopes_ok: false,
        missing_scopes: MISSING_PLAYBACK_SCOPES,
      },
      lastfm: { connected: false, paired: false, account: null },
    };

    const startSpy = vi.spyOn(api, 'startSpotifyPair').mockResolvedValue({
      authorize_url: 'https://accounts.spotify.com/authorize?show_dialog=true&state=test',
    });
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(null);
    const pairStatusSpy = vi.spyOn(api, 'pairStatus').mockResolvedValue({
      user_id: 'uid-alice',
      signed_in: true,
      spotify: {
        connected: true,
        paired: true,
        account: 'alice',
        scopes_ok: true,
        missing_scopes: [],
      },
      lastfm: { connected: false, paired: false, account: null },
    });

    render(SettingsDrawer);

    expect(screen.getByText('Permissions needed')).toBeTruthy();
    expect(
      screen.getByText(/user-read-playback-state, user-modify-playback-state/)
    ).toBeTruthy();
    const repairBtn = screen.getByRole('button', { name: 'Re-pair scopes' });
    expect(repairBtn).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Unpair' })).toBeTruthy();

    await fireEvent.click(repairBtn);

    await waitFor(() => {
      expect(startSpy).toHaveBeenCalledWith(undefined, { showDialog: true });
      expect(openSpy).toHaveBeenCalledWith(
        'https://accounts.spotify.com/authorize?show_dialog=true&state=test',
        '_blank',
        expect.stringContaining('noopener')
      );
    });
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy();

    // Simulate returning to the app tab after approving Spotify consent
    window.dispatchEvent(new Event('focus'));

    await waitFor(() => {
      expect(pairStatusSpy).toHaveBeenCalled();
      expect(screen.queryByText('Permissions needed')).toBeNull();
      expect(
        screen.getByText('Spotify permissions updated — all scopes active.')
      ).toBeTruthy();
    });
  });
});
