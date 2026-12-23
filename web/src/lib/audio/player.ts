import { api, type AudioPreviewResponse, type ScoredTrack } from '../api';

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

  setPlaylist(tracks: ScoredTrack[]): void {
    this.tracks = tracks;
    this.pause();
    this.state.index = 0;
    this.state.progress = 0;
    this.state.currentTimeSec = 0;
    this.state.error = null;
    if (tracks.length > 0) {
      void this.selectTrack(0, false);
    } else {
      this.state.previewUrl = null;
      this.state.artworkUrl = null;
      this.state.previewSource = 'none';
      this.state.spotifyUri = null;
      this.state.spotifyEmbedUrl = null;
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
      this.state.previewUrl = meta.preview_url;
      this.state.artworkUrl = meta.artwork_url;
      this.state.previewSource = meta.source;
      this.state.spotifyUri = meta.spotify_uri ?? item.track.spotify_uri ?? null;
      this.state.spotifyEmbedUrl =
        meta.spotify_embed_url ??
        (this.state.spotifyUri?.startsWith('spotify:track:')
          ? `https://open.spotify.com/embed/track/${this.state.spotifyUri.slice('spotify:track:'.length)}`
          : null);
      this.state.loading = false;

      if (autoPlay && meta.preview_url) {
        await this.playCurrentUrl(meta.preview_url);
      } else {
        this.emit();
      }
    } catch {
      if (this.state.index !== index) return;
      this.state.loading = false;
      this.state.previewUrl = null;
      this.state.previewSource = 'none';
      this.state.spotifyUri = item.track.spotify_uri ?? null;
      this.state.spotifyEmbedUrl =
        this.state.spotifyUri?.startsWith('spotify:track:')
          ? `https://open.spotify.com/embed/track/${this.state.spotifyUri.slice('spotify:track:'.length)}`
          : null;
      this.emit();
    }
  }

  private async playCurrentUrl(url: string): Promise<void> {
    const el = this.ensureAudio();
    if (!el) return;
    if (el.src !== url) el.src = url;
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
