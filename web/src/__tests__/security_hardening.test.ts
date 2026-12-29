/// <reference types="node" />
import { describe, expect, it } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import {
  isAllowedSpotifyAuthUrl,
  isAllowedSpotifyEmbedUrl,
  sanitizeArtworkUrl,
  sanitizeAudioPreviewUrl,
  sanitizeExternalUrl,
  sanitizeSpotifyAuthUrl,
  sanitizeSpotifyEmbedUrl,
} from '../lib/urlSafety';
import { parseA2uiEnvelopes, resolveA2uiValue } from '../lib/a2ui/types';

const REPO_ROOT = path.resolve(__dirname, '../../..');
const FIREBASE_JSON_PATH = path.join(REPO_ROOT, 'firebase_cfg', 'firebase.json');
const SW_JS_PATH = path.join(REPO_ROOT, 'web', 'public', 'sw.js');
const ND_ANALYTICS_PATH = path.join(REPO_ROOT, 'web', 'public', 'nd-analytics.js');

describe('urlSafety helpers', () => {
  it('enforces https-only external URLs without embedded credentials', () => {
    expect(sanitizeExternalUrl('https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M')).toBe(
      'https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M'
    );
    expect(sanitizeExternalUrl('javascript:alert(1)')).toBeNull();
    expect(sanitizeExternalUrl('data:text/html,<svg onload=alert(1)>')).toBeNull();
    expect(sanitizeExternalUrl('http://open.spotify.com/playlist/abc')).toBeNull();
    expect(sanitizeExternalUrl('//evil.example/foo')).toBeNull();
    expect(sanitizeExternalUrl('https://user:pass@open.spotify.com/playlist/abc')).toBeNull();
    expect(
      sanitizeExternalUrl('https://evil.example/playlist/abc', ['open.spotify.com'])
    ).toBeNull();
  });

  it('strictly validates Spotify embed and OAuth authorize URLs', () => {
    expect(
      sanitizeSpotifyEmbedUrl('https://open.spotify.com/embed/track/4uLU6hMCjMI75M1A2tKUQC?theme=0')
    ).toBe('https://open.spotify.com/embed/track/4uLU6hMCjMI75M1A2tKUQC?theme=0');
    expect(isAllowedSpotifyEmbedUrl('https://open.spotify.com/embed/playlist/abc123')).toBe(true);
    expect(isAllowedSpotifyEmbedUrl('https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC')).toBe(
      false
    );
    expect(isAllowedSpotifyEmbedUrl('https://open.spotify.com.evil.com/embed/track/abc')).toBe(
      false
    );

    expect(
      sanitizeSpotifyAuthUrl('https://accounts.spotify.com/authorize?client_id=abc&state=xyz')
    ).toBe('https://accounts.spotify.com/authorize?client_id=abc&state=xyz');
    expect(isAllowedSpotifyAuthUrl('https://accounts.spotify.com/en/authorize?foo=1')).toBe(true);
    expect(isAllowedSpotifyAuthUrl('https://accounts.spotify.com/evil')).toBe(false);
    expect(isAllowedSpotifyAuthUrl('http://accounts.spotify.com/authorize')).toBe(false);
  });

  it('validates media preview and artwork URLs against CSP hosts', () => {
    expect(
      sanitizeAudioPreviewUrl('https://audio-ssl.itunes.apple.com/itunes-assets/AudioPreview/foo.m4a')
    ).toBe('https://audio-ssl.itunes.apple.com/itunes-assets/AudioPreview/foo.m4a');
    expect(sanitizeAudioPreviewUrl('https://cdns-preview-1.dzcdn.net/stream/c-123.mp3')).toBe(
      'https://cdns-preview-1.dzcdn.net/stream/c-123.mp3'
    );
    expect(sanitizeAudioPreviewUrl('https://evil.example/audio.mp3')).toBeNull();

    expect(sanitizeArtworkUrl('https://i.scdn.co/image/ab67616d0000b273')).toBe(
      'https://i.scdn.co/image/ab67616d0000b273'
    );
    expect(sanitizeArtworkUrl('https://is1-ssl.mzstatic.com/image/thumb/cover.jpg')).toBe(
      'https://is1-ssl.mzstatic.com/image/thumb/cover.jpg'
    );
    expect(sanitizeArtworkUrl('http://i.scdn.co/image/123')).toBeNull();
  });
});

describe('A2UI prototype pollution guard', () => {
  it('blocks __proto__, constructor, and prototype path segments', () => {
    const parsed = parseA2uiEnvelopes([
      {
        updateDataModel: {
          surfaceId: 's',
          path: '/__proto__/polluted',
          value: 'yes',
        },
      },
      {
        updateDataModel: {
          surfaceId: 's',
          path: '/constructor/prototype/polluted',
          value: 'yes',
        },
      },
    ]);
    expect(({} as Record<string, unknown>).polluted).toBeUndefined();
    expect(resolveA2uiValue({ path: '/__proto__' }, parsed.dataModel)).toBeUndefined();
    expect(resolveA2uiValue({ path: '/toString' }, parsed.dataModel)).toBeUndefined();
  });
});

describe('firebase.json edge security & cache invariants', () => {
  const cfg = JSON.parse(fs.readFileSync(FIREBASE_JSON_PATH, 'utf-8')) as {
    hosting: {
      rewrites: Array<{ source: string; destination?: string; run?: { serviceId: string } }>;
      headers: Array<{ source: string; headers: Array<{ key: string; value: string }> }>;
    };
  };

  it('preserves required rewrites including /mcp, /mcp/**, /assets/** non-SPA fallback, and final ** fallback', () => {
    const sources = cfg.hosting.rewrites.map((r) => r.source);
    for (const req of [
      '/api/**',
      '/auth/**',
      '/callback',
      '/mcp',
      '/mcp/**',
      '/legacy',
      '/healthz',
      '/share/**',
    ]) {
      expect(sources).toContain(req);
    }
    const assetsIdx = sources.indexOf('/assets/**');
    const fallbackIdx = sources.indexOf('**');
    expect(assetsIdx).toBeGreaterThan(-1);
    expect(fallbackIdx).toBe(sources.length - 1);
    expect(assetsIdx).toBeLessThan(fallbackIdx);
    expect(cfg.hosting.rewrites[assetsIdx].destination).not.toBe('/index.html');
    expect(cfg.hosting.rewrites[fallbackIdx].destination).toBe('/index.html');
  });

  it('preserves COOP unsafe-none, Permissions-Policy invariants, and tightened CSP', () => {
    const catchAll = cfg.hosting.headers.find((b) => b.source === '**');
    expect(catchAll).toBeTruthy();
    const map = Object.fromEntries(catchAll!.headers.map((h) => [h.key, h.value]));

    expect(map['Cross-Origin-Opener-Policy']).toBe('unsafe-none');
    expect(map['Cross-Origin-Resource-Policy']).toBe('same-origin');
    expect(map['X-Frame-Options']).toBe('DENY');
    expect(map['Permissions-Policy']).toContain('geolocation=(self)');
    expect(map['Permissions-Policy']).toContain('microphone=(self)');
    expect(map['Permissions-Policy']).not.toContain('interest-cohort');

    const csp = map['Content-Security-Policy'];
    const directives = Object.fromEntries(
      csp
        .split(';')
        .map((part) => part.trim())
        .filter(Boolean)
        .map((part) => {
          const [name, ...tokens] = part.split(/\s+/);
          return [name.toLowerCase(), tokens];
        })
    );

    expect(directives['script-src']).not.toContain('https://netdev.be');
    expect(directives['script-src']).not.toContain('https://*.googletagmanager.com');
    expect(directives['script-src']).toContain('https://www.googletagmanager.com');

    expect(directives['connect-src']).not.toContain('https://netdev.be');
    expect(directives['connect-src']).not.toContain('https://api.spotify.com');
    expect(directives['connect-src']).not.toContain('https://ws.audioscrobbler.com');
    expect(directives['connect-src']).not.toContain('https://itunes.apple.com');
    expect(directives['connect-src']).not.toContain('https://*.mzstatic.com');
    expect(directives['connect-src']).not.toContain('https://i.scdn.co');
    expect(directives['connect-src']).not.toContain('https://lastfm.freetls.fastly.net');
    expect(directives['connect-src']).not.toContain('https://*.googleusercontent.com');

    expect(directives['style-src-elem']).toEqual(["'self'", 'https://fonts.googleapis.com']);
    expect(directives['style-src-attr']).toEqual(["'unsafe-inline'"]);
    expect(directives['frame-ancestors']).toEqual(["'none'"]);
  });

  it('places public catalog Cache-Control carve-outs after /api/** no-store', () => {
    const sources = cfg.hosting.headers.map((b) => b.source);
    const apiIdx = sources.indexOf('/api/**');
    expect(apiIdx).toBeGreaterThan(-1);
    for (const pub of ['/api/themes', '/api/genres', '/api/sky/geocaches']) {
      const idx = sources.indexOf(pub);
      expect(idx).toBeGreaterThan(apiIdx);
    }
    expect(sources).not.toContain('/api/stage/init');
  });
});

describe('sw.js & nd-analytics.js invariants', () => {
  it('sw.js ignores excluded paths, guards against HTML cache poisoning, and bumps to v19', () => {
    const sw = fs.readFileSync(SW_JS_PATH, 'utf-8');
    expect(sw).toContain("CACHE_PREFIX + 'v19'");
    expect(sw).toContain('isHtmlResponse');
    expect(sw).toContain("url.origin !== self.location.origin");
    for (const excluded of [
      '/api/',
      '/mcp',
      '/__/auth/',
      '/auth/',
      '/callback',
      '/share/',
      '/.well-known/',
      '/nd-analytics.js',
      '/sw.js',
    ]) {
      expect(sw).toContain(excluded);
    }
  });

  it('nd-analytics.js strips query strings on netdev/barogroove estate', () => {
    const js = fs.readFileSync(ND_ANALYTICS_PATH, 'utf-8');
    expect(js).toContain('stripQuery: true');
  });
});
