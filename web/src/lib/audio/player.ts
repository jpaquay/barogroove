import { api, type AudioPreviewResponse, type ScoredTrack } from '../api';
import {
  sanitizeArtworkUrl,
  sanitizeAudioPreviewUrl,
  sanitizeSpotifyEmbedUrl,
} from '../urlSafety';

function safeSpotifyEmbedFromTrack(
  spotifyUri?: string | null,
  rawEmbedUrl?: string | null
): string | null {
  const safeDirect = sanitizeSpotifyEmbedUrl(rawEmbedUrl);
  if (safeDirect) return safeDirect;
  if (spotifyUri?.startsWith('spotify:track:')) {
    const id = spotifyUri.slice('spotify:track:'.length);
    return sanitizeSpotifyEmbedUrl(`https://open.spotify.com/embed/track/${id}`);
  }
  return null;
}

export interface PlayerSnapshot {
  index: number;
  playing: boolean;
  loading: boolean;
  progress: number; // 0..1
  currentTimeSec: number;
  durationSec: number;
  previewUrl: string | null;
  artworkUrl: string | null;
  previewSource: 'itunes' | 'deezer' | 'none';
  spotifyUri: string | null;
  spotifyEmbedUrl: string | null;
  error: string | null;
}

class PreviewAudioEngine {
  private audio: HTMLAudioElement | null = null;
  private previewCache = new Map<string, AudioPreviewResponse>();
  private tracks: ScoredTrack[] = [];
  private listeners = new Set<(snap: PlayerSnapshot) => void>();

  private state: PlayerSnapshot = {
    index: 0,
    playing: false,
    loading: false,
    progress: 0,
    currentTimeSec: 0,
    durationSec: 30,
    previewUrl: null,
    artworkUrl: null,
    previewSource: 'none',
    spotifyUri: null,
    spotifyEmbedUrl: null,
    error: null,
  };

  subscribe(fn: (snap: PlayerSnapshot) => void): () => void {
    this.listeners.add(fn);
    fn({ ...this.state });
    return () => this.listeners.delete(fn);
  }

  private emit() {
    const snap = { ...this.state };
    for (const fn of this.listeners) fn(snap);
  }

  private ensureAudio(): HTMLAudioElement | null {
    if (typeof window === 'undefined' || typeof Audio === 'undefined') return null;
    if (this.audio) return this.audio;
    const el = new Audio();
    el.preload = 'none';
    el.addEventListener('timeupdate', () => {
      const dur = el.duration && Number.isFinite(el.duration) ? el.duration : 30;
      this.state.currentTimeSec = el.currentTime || 0;
      this.state.durationSec = dur;
      this.state.progress = dur > 0 ? Math.min(1, el.currentTime / dur) : 0;
      this.emit();
    });
    el.addEventListener('ended', () => {
      if (this.state.index + 1 < this.tracks.length) {
        void this.selectTrack(this.state.index + 1, true);
      } else {
        this.state.playing = false;
        this.state.progress = 0;
        this.emit();
      }
    });
    el.addEventListener('error', () => {
      this.state.playing = false;
      this.state.error = 'Audio stream unavailable';
      this.emit();
    });
    this.audio = el;
    return el;
  }

  setPlaylist(tracks: ScoredTrack[], opts: { preload?: boolean } = {}): void {
    this.tracks = tracks;
    this.pause();
    this.state.index = 0;
    this.state.progress = 0;
    this.state.currentTimeSec = 0;
    this.state.error = null;
    this.state.previewUrl = null;
    this.state.artworkUrl = null;
    this.state.previewSource = 'none';
    if (tracks.length > 0 && opts.preload === true) {
      void this.selectTrack(0, false);
    } else {
      const firstUri = tracks[0]?.track.spotify_uri ?? null;
      this.state.spotifyUri = firstUri;
      this.state.spotifyEmbedUrl = safeSpotifyEmbedFromTrack(firstUri, null);
      this.emit();
    }
  }

  async resolveMetadata(track: ScoredTrack): Promise<AudioPreviewResponse> {
    const key = `${track.track.artist.toLowerCase()}::${track.track.title.toLowerCase()}`;
    const hit = this.previewCache.get(key);
    if (hit) return hit;
    const res = await api.audioPreview(track.track.artist, track.track.title);
    this.previewCache.set(key, res);
    return res;
  }

  async selectTrack(index: number, autoPlay: boolean): Promise<void> {
    if (index < 0 || index >= this.tracks.length) return;
    const item = this.tracks[index];
    this.pause();
    this.state.index = index;
    this.state.loading = true;
    this.state.progress = 0;
    this.state.currentTimeSec = 0;
    this.state.error = null;
    this.emit();

    try {
      const meta = await this.resolveMetadata(item);
      if (this.state.index !== index) return;
      const safePreview = sanitizeAudioPreviewUrl(meta.preview_url);
      const safeArtwork = sanitizeArtworkUrl(meta.artwork_url);
      this.state.previewUrl = safePreview;
      this.state.artworkUrl = safeArtwork;
      this.state.previewSource = safePreview ? meta.source : 'none';
      this.state.spotifyUri = meta.spotify_uri ?? item.track.spotify_uri ?? null;
      this.state.spotifyEmbedUrl = safeSpotifyEmbedFromTrack(
        this.state.spotifyUri,
        meta.spotify_embed_url
      );
      this.state.loading = false;

      if (autoPlay && safePreview) {
        await this.playCurrentUrl(safePreview);
      } else {
        this.emit();
      }
    } catch {
      if (this.state.index !== index) return;
      this.state.loading = false;
      this.state.previewUrl = null;
      this.state.previewSource = 'none';
      this.state.spotifyUri = item.track.spotify_uri ?? null;
      this.state.spotifyEmbedUrl = safeSpotifyEmbedFromTrack(this.state.spotifyUri, null);
      this.emit();
    }
  }

  private async playCurrentUrl(url: string): Promise<void> {
    const safeUrl = sanitizeAudioPreviewUrl(url);
    if (!safeUrl) {
      this.state.playing = false;
      this.state.error = 'Blocked unsafe preview URL';
      this.emit();
      return;
    }
    const el = this.ensureAudio();
    if (!el) return;
    if (el.src !== safeUrl) el.src = safeUrl;
    try {
      await el.play();
      this.state.playing = true;
      this.state.error = null;
    } catch {
      this.state.playing = false;
      this.state.error = 'Playback blocked by browser';
    }
    this.emit();
  }

  async togglePlay(): Promise<void> {
    const el = this.ensureAudio();
    if (!el) return;
    if (this.state.playing) {
      this.pause();
      return;
    }
    if (this.state.previewUrl) {
      await this.playCurrentUrl(this.state.previewUrl);
    } else if (this.tracks.length > 0) {
      await this.selectTrack(this.state.index, true);
    }
  }

  pause(): void {
    if (this.audio && !this.audio.paused) {
      this.audio.pause();
    }
    this.state.playing = false;
    this.emit();
  }

  prev(): void {
    if (this.tracks.length === 0) return;
    const target = this.state.index > 0 ? this.state.index - 1 : this.tracks.length - 1;
    void this.selectTrack(target, this.state.playing);
  }

  next(): void {
    if (this.tracks.length === 0) return;
    const target = (this.state.index + 1) % this.tracks.length;
    void this.selectTrack(target, this.state.playing);
  }
}

export const previewPlayer = new PreviewAudioEngine();
