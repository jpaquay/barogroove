/// Bounded offline saved-playlist deck backed by `shared_preferences`.
///
/// Stores lightweight snapshots of forged playlists (metadata, track summaries,
/// and optional SVG barograph postcard markup) so users can inspect recent sets
/// in the Almanac even when the network or backend is unavailable.
library;

import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../api/models.dart';

/// Minimal, serialisable track summary persisted inside an [OfflineDeckEntry].
@immutable
class OfflineTrackSummary {
  const OfflineTrackSummary({
    required this.title,
    required this.artist,
    this.album = '',
    this.role = '',
    this.durationMs = 0,
  });

  final String title;
  final String artist;
  final String album;
  final String role;
  final int durationMs;

  factory OfflineTrackSummary.fromScoredTrack(ScoredTrack scored) {
    return OfflineTrackSummary(
      title: scored.track.title,
      artist: scored.track.artist,
      album: scored.track.album,
      role: scored.role,
      durationMs: scored.track.durationMs > 0 ? scored.track.durationMs : 0,
    );
  }

  Map<String, Object?> toJson() => <String, Object?>{
        'title': title,
        'artist': artist,
        if (album.isNotEmpty) 'album': album,
        if (role.isNotEmpty) 'role': role,
        if (durationMs > 0) 'duration_ms': durationMs,
      };

  static OfflineTrackSummary? tryFromJson(Object? raw) {
    if (raw is! Map<Object?, Object?>) return null;
    final Object? rawTitle = raw['title'];
    final Object? rawArtist = raw['artist'];
    if (rawTitle is! String || rawTitle.trim().isEmpty) return null;
    if (rawArtist is! String || rawArtist.trim().isEmpty) return null;
    final Object? rawAlbum = raw['album'];
    final Object? rawRole = raw['role'];
    final int durationMs = _asInt(raw['duration_ms']) ?? 0;
    return OfflineTrackSummary(
      title: rawTitle.trim(),
      artist: rawArtist.trim(),
      album: rawAlbum is String ? rawAlbum.trim() : '',
      role: rawRole is String ? rawRole.trim() : '',
      durationMs: durationMs < 0 ? 0 : durationMs,
    );
  }
}

/// Persisted snapshot of a single forged playlist for offline inspection.
@immutable
class OfflineDeckEntry {
  const OfflineDeckEntry({
    required this.id,
    required this.title,
    required this.themeId,
    required this.trackCount,
    required this.durationMin,
    required this.savedAtIso,
    this.bpmAvg,
    this.postcardSvg,
    this.tracks = const <OfflineTrackSummary>[],
  });

  final String id;
  final String title;
  final String themeId;
  final int trackCount;
  final int durationMin;
  final double? bpmAvg;
  final String savedAtIso;
  final String? postcardSvg;
  final List<OfflineTrackSummary> tracks;

  factory OfflineDeckEntry.fromPlaylist(
    Playlist playlist, {
    double? bpmAvg,
    String? postcardSvg,
    DateTime? savedAt,
  }) {
    final int totalMs = playlist.tracks.fold<int>(
      0,
      (int sum, ScoredTrack st) =>
          sum + (st.track.durationMs > 0 ? st.track.durationMs : 0),
    );
    final int durationMin = totalMs > 0 ? (totalMs / 60000).round() : 0;
    final String? cleanSvg =
        postcardSvg != null && postcardSvg.trim().isNotEmpty
            ? postcardSvg
            : null;
    final double? cleanBpm =
        bpmAvg != null && bpmAvg.isFinite && bpmAvg > 0 ? bpmAvg : null;
    final String fallbackId = playlist.id.trim().isNotEmpty
        ? playlist.id.trim()
        : '${playlist.title.trim()}_${playlist.createdAt.trim()}';
    return OfflineDeckEntry(
      id: fallbackId,
      title: playlist.title.trim().isNotEmpty
          ? playlist.title.trim()
          : 'Untitled set',
      themeId: playlist.themeId.trim(),
      trackCount: playlist.tracks.length,
      durationMin: durationMin,
      bpmAvg: cleanBpm,
      savedAtIso: (savedAt ?? DateTime.now().toUtc()).toIso8601String(),
      postcardSvg: cleanSvg,
      tracks: playlist.tracks
          .map(OfflineTrackSummary.fromScoredTrack)
          .toList(growable: false),
    );
  }

  Map<String, Object?> toJson() => <String, Object?>{
        'id': id,
        'title': title,
        'theme_id': themeId,
        'track_count': trackCount,
        'duration_min': durationMin,
        if (bpmAvg != null && bpmAvg!.isFinite) 'bpm_avg': bpmAvg,
        'saved_at_iso': savedAtIso,
        if (postcardSvg != null && postcardSvg!.isNotEmpty)
          'postcard_svg': postcardSvg,
        'tracks': tracks
            .map((OfflineTrackSummary t) => t.toJson())
            .toList(growable: false),
      };

  static OfflineDeckEntry? tryFromJson(Object? raw) {
    if (raw is! Map<Object?, Object?>) return null;
    final Object? rawId = raw['id'];
    final Object? rawTitle = raw['title'];
    if (rawId is! String || rawId.trim().isEmpty) return null;
    if (rawTitle is! String || rawTitle.trim().isEmpty) return null;

    final Object? rawThemeId = raw['theme_id'];
    final Object? rawSavedAt = raw['saved_at_iso'];
    final Object? rawSvg = raw['postcard_svg'];
    final Object? rawTracks = raw['tracks'];

    final List<OfflineTrackSummary> parsedTracks = <OfflineTrackSummary>[];
    if (rawTracks is List<Object?>) {
      for (final Object? item in rawTracks) {
        final OfflineTrackSummary? summary =
            OfflineTrackSummary.tryFromJson(item);
        if (summary != null) {
          parsedTracks.add(summary);
        }
      }
    }

    final int parsedTrackCount = _asInt(raw['track_count']) ?? parsedTracks.length;
    final int parsedDurationMin = _asInt(raw['duration_min']) ?? 0;
    final double? parsedBpm = _asFiniteDouble(raw['bpm_avg']);

    return OfflineDeckEntry(
      id: rawId.trim(),
      title: rawTitle.trim(),
      themeId: rawThemeId is String ? rawThemeId.trim() : '',
      trackCount: parsedTrackCount < 0 ? 0 : parsedTrackCount,
      durationMin: parsedDurationMin < 0 ? 0 : parsedDurationMin,
      bpmAvg: parsedBpm != null && parsedBpm > 0 ? parsedBpm : null,
      savedAtIso: rawSavedAt is String ? rawSavedAt : '',
      postcardSvg:
          rawSvg is String && rawSvg.trim().isNotEmpty ? rawSvg : null,
      tracks: List<OfflineTrackSummary>.unmodifiable(parsedTracks),
    );
  }
}

/// Bounded (`maxEntries = 20`) FIFO persistence store for offline deck sets.
///
/// Deduplicates by [OfflineDeckEntry.id], stores newest-first, evicts the
/// oldest entries once [maxEntries] is exceeded, and degrades safely on
/// corrupt JSON or unavailable storage.
class OfflineDeckStore {
  OfflineDeckStore({
    Future<SharedPreferences>? preferences,
    this.maxEntries = defaultMaxEntries,
  })  : assert(maxEntries > 0),
        _preferences = preferences ?? SharedPreferences.getInstance();

  static const String storageKey = 'bg.offline.deck.v1';
  static const int defaultMaxEntries = 20;

  final int maxEntries;
  final Future<SharedPreferences> _preferences;

  Future<List<OfflineDeckEntry>> load() async {
    try {
      final SharedPreferences prefs = await _preferences;
      final String? raw = prefs.getString(storageKey);
      if (raw == null || raw.trim().isEmpty) {
        return const <OfflineDeckEntry>[];
      }
      final Object? decoded = jsonDecode(raw);
      if (decoded is! List<Object?>) {
        return const <OfflineDeckEntry>[];
      }
      final Set<String> seenIds = <String>{};
      final List<OfflineDeckEntry> entries = <OfflineDeckEntry>[];
      for (final Object? item in decoded) {
        final OfflineDeckEntry? entry = OfflineDeckEntry.tryFromJson(item);
        if (entry != null && seenIds.add(entry.id)) {
          entries.add(entry);
          if (entries.length >= maxEntries) break;
        }
      }
      return List<OfflineDeckEntry>.unmodifiable(entries);
    } catch (_) {
      return const <OfflineDeckEntry>[];
    }
  }

  /// Inserts or replaces [entry] at the front (newest-first) and evicts the
  /// oldest entries beyond [maxEntries] (FIFO).
  Future<List<OfflineDeckEntry>> save(OfflineDeckEntry entry) async {
    final List<OfflineDeckEntry> current = await load();
    final List<OfflineDeckEntry> next = <OfflineDeckEntry>[
      entry,
      for (final OfflineDeckEntry existing in current)
        if (existing.id != entry.id) existing,
    ];
    final List<OfflineDeckEntry> bounded = next.length > maxEntries
        ? next.sublist(0, maxEntries)
        : next;
    await _persist(bounded);
    return List<OfflineDeckEntry>.unmodifiable(bounded);
  }

  /// Removes the snapshot matching [id], if present.
  Future<List<OfflineDeckEntry>> remove(String id) async {
    final List<OfflineDeckEntry> current = await load();
    final List<OfflineDeckEntry> next = <OfflineDeckEntry>[
      for (final OfflineDeckEntry existing in current)
        if (existing.id != id) existing,
    ];
    await _persist(next);
    return List<OfflineDeckEntry>.unmodifiable(next);
  }

  /// Deletes all saved offline snapshots.
  Future<void> clear() async {
    try {
      final SharedPreferences prefs = await _preferences;
      await prefs.remove(storageKey);
    } catch (_) {
      // Storage unavailable — best-effort cleanup.
    }
  }

  Future<void> _persist(List<OfflineDeckEntry> entries) async {
    try {
      final SharedPreferences prefs = await _preferences;
      final String encoded = jsonEncode(
        entries
            .map((OfflineDeckEntry e) => e.toJson())
            .toList(growable: false),
      );
      await prefs.setString(storageKey, encoded);
    } catch (_) {
      // Storage unavailable or quota exceeded — never crash the caller.
    }
  }
}

/// Riverpod notifier exposing the live bounded list of offline deck snapshots.
class OfflineDeckController extends StateNotifier<List<OfflineDeckEntry>> {
  OfflineDeckController({OfflineDeckStore? store})
      : _store = store ?? OfflineDeckStore(),
        super(const <OfflineDeckEntry>[]) {
    restored = _restore();
  }

  final OfflineDeckStore _store;
  bool _hasLocalWrite = false;
  Future<void> _mutationQueue = Future<void>.value();

  /// Completes once the initial persisted snapshot list has been read.
  late final Future<void> restored;

  Future<void> _restore() async {
    final List<OfflineDeckEntry> loaded = await _store.load();
    if (!_hasLocalWrite && mounted) {
      state = loaded;
    }
  }

  Future<void> _enqueue(Future<void> Function() task) {
    final Future<void> next = _mutationQueue.then((_) => task());
    _mutationQueue = next.catchError((Object _) {});
    return next;
  }

  Future<void> refresh() => _enqueue(() async {
        final List<OfflineDeckEntry> loaded = await _store.load();
        if (mounted) state = loaded;
      });

  Future<void> save(OfflineDeckEntry entry) {
    _hasLocalWrite = true;
    return _enqueue(() async {
      final List<OfflineDeckEntry> updated = await _store.save(entry);
      if (mounted) state = updated;
    });
  }

  Future<void> savePlaylist(
    Playlist playlist, {
    double? bpmAvg,
    String? postcardSvg,
    DateTime? savedAt,
  }) =>
      save(
        OfflineDeckEntry.fromPlaylist(
          playlist,
          bpmAvg: bpmAvg,
          postcardSvg: postcardSvg,
          savedAt: savedAt,
        ),
      );

  Future<void> remove(String id) {
    _hasLocalWrite = true;
    return _enqueue(() async {
      final List<OfflineDeckEntry> updated = await _store.remove(id);
      if (mounted) state = updated;
    });
  }

  Future<void> clear() {
    _hasLocalWrite = true;
    return _enqueue(() async {
      await _store.clear();
      if (mounted) state = const <OfflineDeckEntry>[];
    });
  }
}

final Provider<OfflineDeckStore> offlineDeckStoreProvider =
    Provider<OfflineDeckStore>(
  (Ref ref) => OfflineDeckStore(),
);

final StateNotifierProvider<OfflineDeckController, List<OfflineDeckEntry>>
    offlineDeckEntriesProvider =
    StateNotifierProvider<OfflineDeckController, List<OfflineDeckEntry>>(
  (Ref ref) => OfflineDeckController(
    store: ref.watch(offlineDeckStoreProvider),
  ),
);

int? _asInt(Object? value) {
  if (value is int) return value;
  if (value is double && value.isFinite) return value.round();
  return null;
}

double? _asFiniteDouble(Object? value) {
  if (value is num) {
    final double d = value.toDouble();
    return d.isFinite ? d : null;
  }
  return null;
}
