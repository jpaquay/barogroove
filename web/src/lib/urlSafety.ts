/**
 * Pure URL validation and sanitization helpers for external links, OAuth redirects,
 * Spotify embeds, and media/artwork URLs.
 *
 * Enforces `https:` only (rejecting `javascript:`, `data:`, `vbscript:`, `http:`,
 * and embedded credentials) plus strict hostname/path allowlists matching CSP.
 */

const SPOTIFY_EMBED_PATH_RE = /^\/embed\/(?:track|playlist|album|artist|episode|show)\/[A-Za-z0-9]+$/;
const SPOTIFY_AUTH_PATH_RE = /^\/(?:[a-z]{2}(?:-[a-z]{2})?\/)?authorize\/?$/i;

function matchesHost(hostname: string, pattern: string): boolean {
  const host = hostname.toLowerCase();
  const pat = pattern.toLowerCase().trim();
  if (!pat) return false;
  if (pat.startsWith('*.')) {
    const suffix = pat.slice(1); // '.example.com'
    return host.endsWith(suffix) && host.length > suffix.length;
  }
  return host === pat;
}

/**
 * Parse `raw` as an absolute `https:` URL with no embedded credentials.
 * When `allowedHosts` is provided, the hostname must match one of the entries
 * (exact host or `*.domain` wildcard).
 */
export function sanitizeExternalUrl(
  raw: unknown,
  allowedHosts?: readonly string[]
): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.startsWith('//')) return null;

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }

  if (parsed.protocol !== 'https:') return null;
  if (parsed.username || parsed.password) return null;

  if (allowedHosts && allowedHosts.length > 0) {
    const ok = allowedHosts.some((pat) => matchesHost(parsed.hostname, pat));
    if (!ok) return null;
  }

  return parsed.toString();
}

/**
 * Validate and normalize a Spotify embed iframe URL (`https://open.spotify.com/embed/<kind>/<id>`).
 */
export function sanitizeSpotifyEmbedUrl(raw: unknown): string | null {
  const safe = sanitizeExternalUrl(raw, ['open.spotify.com']);
  if (!safe) return null;
  const parsed = new URL(safe);
  if (!SPOTIFY_EMBED_PATH_RE.test(parsed.pathname)) return null;
  return parsed.toString();
}

export function isAllowedSpotifyEmbedUrl(raw: unknown): boolean {
  return sanitizeSpotifyEmbedUrl(raw) !== null;
}

/**
 * Validate and normalize a Spotify OAuth authorization URL (`https://accounts.spotify.com/authorize...`).
 */
export function sanitizeSpotifyAuthUrl(raw: unknown): string | null {
  const safe = sanitizeExternalUrl(raw, ['accounts.spotify.com']);
  if (!safe) return null;
  const parsed = new URL(safe);
  if (!SPOTIFY_AUTH_PATH_RE.test(parsed.pathname)) return null;
  return parsed.toString();
}

export function isAllowedSpotifyAuthUrl(raw: unknown): boolean {
  return sanitizeSpotifyAuthUrl(raw) !== null;
}

const MEDIA_ALLOWED_HOSTS = [
  '*.apple.com',
  '*.mzstatic.com',
  '*.dzcdn.net',
  'p.scdn.co',
] as const;

const IMAGE_ALLOWED_HOSTS = [
  '*.mzstatic.com',
  '*.dzcdn.net',
  'i.scdn.co',
  '*.scdn.co',
  'lastfm.freetls.fastly.net',
  '*.googleusercontent.com',
] as const;

/**
 * Validate an external 30s audio preview URL against CSP `media-src` hosts.
 */
export function sanitizeAudioPreviewUrl(raw: unknown): string | null {
  return sanitizeExternalUrl(raw, MEDIA_ALLOWED_HOSTS);
}

/**
 * Validate an external album artwork URL against CSP `img-src` hosts.
 */
export function sanitizeArtworkUrl(raw: unknown): string | null {
  return sanitizeExternalUrl(raw, IMAGE_ALLOWED_HOSTS);
}
