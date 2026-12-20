/// Typed HTTP client and immutable models for the Creative Atmospheric Lab:
///
/// * `POST /api/sky/simulate` — counterfactual "What-If Sky Lab" simulator.
/// * `GET /api/sky/forecast` — 3h/6h "Storm Approaching" forecast lookahead.
/// * `POST /api/lab/postcard.svg` — 1200x630 SVG Barograph Postcard from sliders.
/// * `GET /api/forge/{playlist_id}/postcard.svg` — SVG postcard for a playlist.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:http/http.dart' as http;

import '../../../a2ui/messages.dart';
import '../../../api/auth_interceptor.dart';
import '../../../api/client.dart';
import '../../../api/models.dart';
import '../../../config.dart';
import '../../../providers.dart';

// ===========================================================================
// Models — POST /api/sky/simulate
// ===========================================================================

/// Counterfactual slider request sent to `POST /api/sky/simulate` and
/// `POST /api/lab/postcard.svg`.
@immutable
class SkySimulationRequest {
  const SkySimulationRequest({
    this.pressureTrend6h,
    this.goldenHourProximity,
    this.gustVariance,
    this.sky,
    this.scenario,
    this.themeId,
    this.genreId,
    this.length = 18,
    this.locationLabel,
    this.title,
    this.headline,
    this.pressureSeries,
    this.durationMin,
    this.frontEtaMin,
  });

  /// Normalised 6h barometric trend in `[-1.0, 1.0]` (`hPa / 12.0`).
  final double? pressureTrend6h;

  /// Normalised golden hour proximity in `[0.0, 1.0]`.
  final double? goldenHourProximity;

  /// Normalised gust variance in `[0.0, 1.0]`.
  final double? gustVariance;

  /// Optional baseline SkyVector map before slider overrides.
  final Map<String, double>? sky;
  final String? scenario;
  final String? themeId;
  final String? genreId;
  final int length;
  final String? locationLabel;

  /// Optional postcard-only fields (ignored by `/api/sky/simulate`).
  final String? title;
  final String? headline;
  final List<double>? pressureSeries;

  /// Optional timed setlist listening window in minutes (`15..180`).
  final int? durationMin;

  /// Optional minutes until incoming weather front or sunset peak (`0..180`).
  final int? frontEtaMin;

  /// Converts a signed hPa/6h slider reading (`-12..+12 hPa`) into the
  /// normalised `[-1.0, 1.0]` `pressure_trend_6h` contract value.
  static double hpaToNormalizedTrend(double hpa) =>
      (hpa / 12.0).clamp(-1.0, 1.0);

  /// Converts a normalised `[-1.0, 1.0]` `pressure_trend_6h` into `hPa/6h`.
  static double normalizedTrendToHpa(double normalized) =>
      (normalized * 12.0).clamp(-12.0, 12.0);

  JsonMap toJson({bool includePostcardFields = false}) {
    final JsonMap map = <String, Object?>{
      'length': length.clamp(4, 60),
    };
    if (sky != null && sky!.isNotEmpty) {
      map['sky'] = sky;
    }
    if (scenario != null && scenario!.isNotEmpty) {
      map['scenario'] = scenario;
    }
    if (pressureTrend6h != null) {
      map['pressure_trend_6h'] = pressureTrend6h!.clamp(-1.0, 1.0);
    }
    if (goldenHourProximity != null) {
      map['golden_hour_proximity'] = goldenHourProximity!.clamp(0.0, 1.0);
    }
    if (gustVariance != null) {
      map['gust_variance'] = gustVariance!.clamp(0.0, 1.0);
    }
    if (themeId != null && themeId!.isNotEmpty) {
      map['theme_id'] = themeId;
    }
    if (genreId != null && genreId!.isNotEmpty) {
      map['genre_id'] = genreId;
    }
    if (locationLabel != null && locationLabel!.trim().isNotEmpty) {
      map['location_label'] = locationLabel!.trim();
    }
    if (durationMin != null) {
      map['duration_min'] = durationMin!.clamp(
        TimedSetlistConfig.minDurationMin,
        TimedSetlistConfig.maxDurationMin,
      );
    }
    if (frontEtaMin != null) {
      map['front_eta_min'] = frontEtaMin!.clamp(
        TimedSetlistConfig.minFrontEtaMin,
        TimedSetlistConfig.maxFrontEtaMin,
      );
    }
    if (includePostcardFields) {
      if (title != null && title!.trim().isNotEmpty) {
        map['title'] = title!.trim();
      }
      if (headline != null && headline!.trim().isNotEmpty) {
        map['headline'] = headline!.trim();
      }
      if (pressureSeries != null && pressureSeries!.isNotEmpty) {
        map['pressure_series'] = pressureSeries;
      }
    }
    return map;
  }
}

/// Top transfer attribution row from `POST /api/sky/simulate`.
@immutable
class SkyTransferAttribution {
  const SkyTransferAttribution({
    required this.skyDim,
    required this.sonicDim,
    required this.contribution,
    required this.direction,
    this.note = '',
  });

  final String skyDim;
  final String sonicDim;
  final double contribution;
  final String direction;
  final String note;

  factory SkyTransferAttribution.fromJson(JsonMap json) {
    final double contrib = asDoubleOrNull(json['contribution']) ?? 0.0;
    return SkyTransferAttribution(
      skyDim: asStringOrNull(json['sky_dim']) ?? '',
      sonicDim: asStringOrNull(json['sonic_dim']) ?? '',
      contribution: contrib,
      direction:
          asStringOrNull(json['direction']) ?? (contrib >= 0 ? 'up' : 'down'),
      note: asStringOrNull(json['note']) ?? '',
    );
  }
}

/// Selected ArcShape metadata from `POST /api/sky/simulate`.
@immutable
class SkyArcPreview {
  const SkyArcPreview({
    required this.id,
    required this.name,
    this.description = '',
    this.reason = '',
    this.peakAt = 0.5,
    this.curve = const <double>[],
  });

  final String id;
  final String name;
  final String description;
  final String reason;
  final double peakAt;
  final List<double> curve;

  factory SkyArcPreview.fromJson(JsonMap json) {
    final List<Object?>? rawCurve = asJsonList(json['curve']);
    final List<double> parsedCurve = <double>[
      if (rawCurve != null)
        for (final Object? item in rawCurve)
          if (asDoubleOrNull(item) != null) asDoubleOrNull(item)!,
    ];
    return SkyArcPreview(
      id: asStringOrNull(json['id']) ?? 'steady',
      name: asStringOrNull(json['name']) ?? 'Steady',
      description: asStringOrNull(json['description']) ?? '',
      reason: asStringOrNull(json['reason']) ?? '',
      peakAt: asDoubleOrNull(json['peak_at']) ?? 0.5,
      curve: parsedCurve,
    );
  }
}

/// Suggested theme chip metadata from `POST /api/sky/simulate`.
@immutable
class SkySuggestedTheme {
  const SkySuggestedTheme({
    required this.id,
    required this.name,
    this.tagline = '',
    this.confidence = 0.0,
  });

  final String id;
  final String name;
  final String tagline;
  final double confidence;

  factory SkySuggestedTheme.fromJson(JsonMap json) {
    return SkySuggestedTheme(
      id: asStringOrNull(json['id']) ?? '',
      name: asStringOrNull(json['name']) ?? '',
      tagline: asStringOrNull(json['tagline']) ?? '',
      confidence: asDoubleOrNull(json['confidence']) ?? 0.0,
    );
  }
}

/// Decoded response from `POST /api/sky/simulate`.
@immutable
class SkySimulationResult {
  const SkySimulationResult({
    required this.sky,
    required this.sonic,
    required this.bpm,
    required this.arc,
    required this.suggestedTheme,
    this.skySummary = '',
    this.attributions = const <SkyTransferAttribution>[],
    this.headline = '',
    this.elapsedMs = 0.0,
  });

  final Map<String, double> sky;
  final Map<String, double> sonic;
  final double bpm;
  final SkyArcPreview arc;
  final SkySuggestedTheme suggestedTheme;
  final String skySummary;
  final List<SkyTransferAttribution> attributions;
  final String headline;
  final double elapsedMs;

  SkyTransferAttribution? get topAttribution =>
      attributions.isEmpty ? null : attributions.first;

  factory SkySimulationResult.fromJson(JsonMap json) {
    final JsonMap? arcJson = asJsonMap(json['arc']);
    final JsonMap? suggestedJson =
        asJsonMap(json['suggested_theme']) ?? asJsonMap(json['theme']);
    final JsonMap? rationaleJson = asJsonMap(json['rationale']);
    final List<Object?>? rawAttr = asJsonList(json['attributions']);

    return SkySimulationResult(
      sky: _parseDoubleMap(json['sky']),
      sonic: _parseDoubleMap(json['sonic']),
      bpm: asDoubleOrNull(json['bpm']) ?? 0.0,
      arc: arcJson == null
          ? const SkyArcPreview(id: 'steady', name: 'Steady')
          : SkyArcPreview.fromJson(arcJson),
      suggestedTheme: suggestedJson == null
          ? const SkySuggestedTheme(id: 'petrichor', name: 'Petrichor')
          : SkySuggestedTheme.fromJson(suggestedJson),
      skySummary: asStringOrNull(json['sky_summary']) ?? '',
      attributions: <SkyTransferAttribution>[
        if (rawAttr != null)
          for (final Object? entry in rawAttr)
            if (asJsonMap(entry) != null)
              SkyTransferAttribution.fromJson(asJsonMap(entry)!),
      ],
      headline: asStringOrNull(rationaleJson?['short_headline']) ??
          asStringOrNull(rationaleJson?['headline']) ??
          '',
      elapsedMs: asDoubleOrNull(json['elapsed_ms']) ?? 0.0,
    );
  }
}

// ===========================================================================
// Models — GET /api/sky/forecast
// ===========================================================================

/// Lookahead pressure trajectory point from `GET /api/sky/forecast`.
@immutable
class ForecastTrajectoryPoint {
  const ForecastTrajectoryPoint({
    required this.hoursAhead,
    required this.pressureHpa,
    this.time = '',
  });

  final double hoursAhead;
  final double pressureHpa;
  final String time;

  factory ForecastTrajectoryPoint.fromJson(JsonMap json) {
    return ForecastTrajectoryPoint(
      hoursAhead: asDoubleOrNull(json['hours_ahead']) ?? 0.0,
      pressureHpa: asDoubleOrNull(json['pressure_hpa']) ?? 1013.25,
      time: asStringOrNull(json['time']) ?? '',
    );
  }
}

/// Classification emitted by `GET /api/sky/forecast`.
enum SkyForecastClassification {
  frontApproaching('front_approaching', 'Storm approaching'),
  clearingRidge('clearing_ridge', 'Clearing ridge'),
  steady('steady', 'Steady barometer');

  const SkyForecastClassification(this.id, this.label);

  final String id;
  final String label;

  static SkyForecastClassification parse(String? raw) {
    return switch (raw) {
      'front_approaching' => SkyForecastClassification.frontApproaching,
      'clearing_ridge' => SkyForecastClassification.clearingRidge,
      _ => SkyForecastClassification.steady,
    };
  }
}

/// Decoded response from `GET /api/sky/forecast`.
@immutable
class SkyForecastResult {
  const SkyForecastResult({
    required this.classification,
    required this.horizonHours,
    required this.pressureSlope3h,
    required this.pressureSlope6h,
    required this.note,
    required this.bpmCurrent,
    required this.bpmIn6h,
    required this.bpmDelta,
    required this.sonicDelta,
    this.trajectory = const <ForecastTrajectoryPoint>[],
    this.stale = false,
    this.degraded = false,
  });

  final SkyForecastClassification classification;
  final int horizonHours;
  final double pressureSlope3h;
  final double pressureSlope6h;
  final String note;
  final double bpmCurrent;
  final double bpmIn6h;
  final double bpmDelta;
  final Map<String, double> sonicDelta;
  final List<ForecastTrajectoryPoint> trajectory;
  final bool stale;
  final bool degraded;

  double get valenceDelta => sonicDelta['valence'] ?? 0.0;
  double get energyDelta => sonicDelta['energy'] ?? 0.0;

  factory SkyForecastResult.fromJson(JsonMap json) {
    final JsonMap? shiftJson = asJsonMap(json['sonic_shift']);
    final List<Object?>? rawTrajectory = asJsonList(json['trajectory']);

    return SkyForecastResult(
      classification: SkyForecastClassification.parse(
        asStringOrNull(json['classification']),
      ),
      horizonHours: (asDoubleOrNull(json['horizon_hours']) ?? 6).round(),
      pressureSlope3h: asDoubleOrNull(json['pressure_slope_3h']) ?? 0.0,
      pressureSlope6h: asDoubleOrNull(json['pressure_slope_6h']) ?? 0.0,
      note: asStringOrNull(json['note']) ?? '',
      bpmCurrent: asDoubleOrNull(shiftJson?['bpm_current']) ?? 0.0,
      bpmIn6h: asDoubleOrNull(shiftJson?['bpm_in_6h']) ?? 0.0,
      bpmDelta: asDoubleOrNull(shiftJson?['bpm_delta']) ?? 0.0,
      sonicDelta: _parseDoubleMap(shiftJson?['delta']),
      trajectory: <ForecastTrajectoryPoint>[
        if (rawTrajectory != null)
          for (final Object? entry in rawTrajectory)
            if (asJsonMap(entry) != null)
              ForecastTrajectoryPoint.fromJson(asJsonMap(entry)!),
      ],
      stale: asBoolOrNull(json['stale']) ?? false,
      degraded: asBoolOrNull(json['degraded']) ?? false,
    );
  }
}

Map<String, double> _parseDoubleMap(Object? raw) {
  final JsonMap? map = asJsonMap(raw);
  if (map == null) return const <String, double>{};
  final Map<String, double> out = <String, double>{};
  for (final MapEntry<String, Object?> entry in map.entries) {
    final double? val = asDoubleOrNull(entry.value);
    if (val != null) {
      out[entry.key] = val;
    }
  }
  return out;
}

// ===========================================================================
// Client
// ===========================================================================

/// Lightweight, injectable client for the Creative Atmospheric Lab endpoints.
class SkyLabApi {
  SkyLabApi({http.Client? client}) : _client = client ?? AuthedClient();

  /// Shared fallback instance for A2UI components rendered outside a custom
  /// test harness.
  static final SkyLabApi shared = SkyLabApi();

  final http.Client _client;

  void dispose() => _client.close();

  /// `POST /api/sky/simulate` — pure-math counterfactual preview.
  Future<ApiResult<SkySimulationResult>> simulate(
    SkySimulationRequest request,
  ) async {
    try {
      final Uri uri = BgConfig.resolve('/api/sky/simulate');
      final http.Response response = await _client
          .post(
            uri,
            headers: const <String, String>{
              'content-type': 'application/json',
              'accept': 'application/json',
            },
            body: jsonEncode(request.toJson()),
          )
          .timeout(BgConfig.requestTimeout);

      if (response.statusCode < 200 || response.statusCode >= 300) {
        return _httpFailure<SkySimulationResult>(response);
      }
      final JsonMap? decoded = asJsonMap(jsonDecode(response.body));
      if (decoded == null) {
        return const ApiFailure<SkySimulationResult>(
          message: 'Sky simulation returned an unexpected payload.',
          kind: ApiFailureKind.decode,
        );
      }
      return ApiOk<SkySimulationResult>(SkySimulationResult.fromJson(decoded));
    } on TimeoutException {
      return const ApiFailure<SkySimulationResult>(
        message: 'Sky simulation timed out.',
        kind: ApiFailureKind.timeout,
      );
    } catch (e) {
      return ApiFailure<SkySimulationResult>(
        message: 'Could not reach sky simulator: $e',
        kind: ApiFailureKind.network,
      );
    }
  }

  /// `GET /api/sky/forecast` — 3h/6h barometric lookahead.
  Future<ApiResult<SkyForecastResult>> forecast({
    double? lat,
    double? lon,
    String? geocacheId,
    String? scenario,
  }) async {
    try {
      final Map<String, String> query = <String, String>{
        if (lat != null) 'lat': lat.toStringAsFixed(4),
        if (lon != null) 'lon': lon.toStringAsFixed(4),
        if (geocacheId != null && geocacheId.isNotEmpty)
          'geocache_id': geocacheId,
        if (scenario != null && scenario.isNotEmpty) 'scenario': scenario,
      };
      final Uri uri = BgConfig.resolve(
        '/api/sky/forecast',
        query.isEmpty ? null : query,
      );
      final http.Response response = await _client
          .get(
            uri,
            headers: const <String, String>{'accept': 'application/json'},
          )
          .timeout(BgConfig.requestTimeout);

      if (response.statusCode < 200 || response.statusCode >= 300) {
        return _httpFailure<SkyForecastResult>(response);
      }
      final JsonMap? decoded = asJsonMap(jsonDecode(response.body));
      if (decoded == null) {
        return const ApiFailure<SkyForecastResult>(
          message: 'Sky forecast returned an unexpected payload.',
          kind: ApiFailureKind.decode,
        );
      }
      return ApiOk<SkyForecastResult>(SkyForecastResult.fromJson(decoded));
    } on TimeoutException {
      return const ApiFailure<SkyForecastResult>(
        message: 'Sky forecast timed out.',
        kind: ApiFailureKind.timeout,
      );
    } catch (e) {
      return ApiFailure<SkyForecastResult>(
        message: 'Could not load forecast lookahead: $e',
        kind: ApiFailureKind.network,
      );
    }
  }

  /// `POST /api/lab/postcard.svg` — renders a 1200x630 SVG postcard from
  /// counterfactual Sky Lab sliders.
  Future<ApiResult<String>> createLabPostcardSvg(
    SkySimulationRequest request,
  ) async {
    try {
      final Uri uri = BgConfig.resolve('/api/lab/postcard.svg');
      final http.Response response = await _client
          .post(
            uri,
            headers: const <String, String>{
              'content-type': 'application/json',
              'accept': 'image/svg+xml',
            },
            body: jsonEncode(request.toJson(includePostcardFields: true)),
          )
          .timeout(BgConfig.requestTimeout);

      if (response.statusCode < 200 || response.statusCode >= 300) {
        return _httpFailure<String>(response);
      }
      if (!response.body.contains('<svg')) {
        return const ApiFailure<String>(
          message: 'Server response did not contain SVG markup.',
          kind: ApiFailureKind.decode,
        );
      }
      return ApiOk<String>(response.body);
    } on TimeoutException {
      return const ApiFailure<String>(
        message: 'Postcard rendering timed out.',
        kind: ApiFailureKind.timeout,
      );
    } catch (e) {
      return ApiFailure<String>(
        message: 'Could not render SVG postcard: $e',
        kind: ApiFailureKind.network,
      );
    }
  }

  /// `GET /api/forge/{playlist_id}/postcard.svg` — renders a 1200x630 SVG
  /// postcard for an existing forged playlist.
  Future<ApiResult<String>> fetchForgePostcardSvg(String playlistId) async {
    final String safeId = Uri.encodeComponent(playlistId.trim());
    if (safeId.isEmpty) {
      return const ApiFailure<String>(
        message: 'Playlist ID is required for postcard export.',
        kind: ApiFailureKind.notFound,
      );
    }
    try {
      final Uri uri = BgConfig.resolve('/api/forge/$safeId/postcard.svg');
      final http.Response response = await _client
          .get(
            uri,
            headers: const <String, String>{'accept': 'image/svg+xml'},
          )
          .timeout(BgConfig.requestTimeout);

      if (response.statusCode < 200 || response.statusCode >= 300) {
        return _httpFailure<String>(response);
      }
      if (!response.body.contains('<svg')) {
        return const ApiFailure<String>(
          message: 'Server response did not contain SVG markup.',
          kind: ApiFailureKind.decode,
        );
      }
      return ApiOk<String>(response.body);
    } on TimeoutException {
      return const ApiFailure<String>(
        message: 'Postcard download timed out.',
        kind: ApiFailureKind.timeout,
      );
    } catch (e) {
      return ApiFailure<String>(
        message: 'Could not fetch playlist postcard: $e',
        kind: ApiFailureKind.network,
      );
    }
  }

  static ApiFailure<T> _httpFailure<T>(http.Response response) {
    final int code = response.statusCode;
    final ApiFailureKind kind = switch (code) {
      401 || 403 => ApiFailureKind.unauthorized,
      404 => ApiFailureKind.notFound,
      >= 500 => ApiFailureKind.server,
      _ => ApiFailureKind.server,
    };
    return ApiFailure<T>(
      message: 'Request failed (HTTP $code).',
      statusCode: code,
      kind: kind,
    );
  }
}

// ===========================================================================
// Riverpod providers
// ===========================================================================

final Provider<SkyLabApi> skyLabApiProvider = Provider<SkyLabApi>((Ref ref) {
  final SkyLabApi api = SkyLabApi();
  ref.onDispose(api.dispose);
  return api;
});

/// Fetches `GET /api/sky/forecast` for the active location/geocache.
///
/// Degrades cleanly to `null` when offline or unreachable so the Forge console
/// never blocks or shows fabricated numbers.
final FutureProvider<SkyForecastResult?> skyForecastProvider =
    FutureProvider<SkyForecastResult?>((Ref ref) async {
  final ForgeSelection selection = ref.watch(forgeSelectionProvider);
  final SkyLabApi api = ref.watch(skyLabApiProvider);
  final ApiResult<SkyForecastResult> res = await api.forecast(
    lat: selection.lat,
    lon: selection.lon,
    geocacheId: selection.geocacheId,
    scenario: selection.scenario,
  );
  return res.valueOrNull;
});

// ===========================================================================
// Timed Setlist Alignment (duration_min & front_eta_min)
// ===========================================================================

/// Immutable configuration for timed setlist alignment (`duration_min` 15..180
/// and `front_eta_min` 0..180), mirroring `backend/app/contracts.py` and
/// `backend/app/forge/arc.py`.
@immutable
class TimedSetlistConfig {
  const TimedSetlistConfig({
    this.enabled = false,
    this.durationMin = defaultDurationMin,
    this.frontEtaMin = defaultFrontEtaMin,
  });

  static const int minDurationMin = 15;
  static const int maxDurationMin = 180;
  static const int defaultDurationMin = 60;

  static const int minFrontEtaMin = 0;
  static const int maxFrontEtaMin = 180;
  static const int defaultFrontEtaMin = 35;

  /// Matches `PEAK_FRACTION_MIN` / `PEAK_FRACTION_MAX` in
  /// `backend/app/forge/arc.py`.
  static const double peakFractionMin = 0.12;
  static const double peakFractionMax = 0.90;

  /// Whether timed setlist fields are active and forwarded in forge payloads.
  final bool enabled;

  /// Target listening window in minutes (`15..180`).
  final int durationMin;

  /// Minutes until incoming weather front or sunset peak (`0..180`).
  final int frontEtaMin;

  int get clampedDurationMin =>
      durationMin.clamp(minDurationMin, maxDurationMin);

  int get clampedFrontEtaMin =>
      frontEtaMin.clamp(minFrontEtaMin, maxFrontEtaMin);

  /// Anchored peak position along the setlist arc in `[0.12, 0.90]`.
  double get peakFraction => (clampedFrontEtaMin / clampedDurationMin)
      .clamp(peakFractionMin, peakFractionMax);

  /// Minute along the setlist where the anchored arc reaches its peak.
  int get peakMinute =>
      (peakFraction * clampedDurationMin).round().clamp(0, clampedDurationMin);

  int? get effectiveDurationMin => enabled ? clampedDurationMin : null;
  int? get effectiveFrontEtaMin => enabled ? clampedFrontEtaMin : null;

  /// JSON fragment merged into `POST /api/forge` or `POST /api/forge/jobs`
  /// request payloads when timed alignment is enabled.
  JsonMap toForgeJsonPatch() {
    if (!enabled) return const <String, Object?>{};
    return <String, Object?>{
      'duration_min': clampedDurationMin,
      'front_eta_min': clampedFrontEtaMin,
    };
  }

  TimedSetlistConfig copyWith({
    bool? enabled,
    int? durationMin,
    int? frontEtaMin,
  }) {
    return TimedSetlistConfig(
      enabled: enabled ?? this.enabled,
      durationMin:
          (durationMin ?? this.durationMin).clamp(minDurationMin, maxDurationMin),
      frontEtaMin:
          (frontEtaMin ?? this.frontEtaMin).clamp(minFrontEtaMin, maxFrontEtaMin),
    );
  }

  @override
  bool operator ==(Object other) {
    return other is TimedSetlistConfig &&
        other.enabled == enabled &&
        other.clampedDurationMin == clampedDurationMin &&
        other.clampedFrontEtaMin == clampedFrontEtaMin;
  }

  @override
  int get hashCode =>
      Object.hash(enabled, clampedDurationMin, clampedFrontEtaMin);
}

/// Builds a `POST /api/forge` JSON payload combining [base] with active timed
/// setlist parameters (`duration_min`, `front_eta_min`).
JsonMap buildTimedForgeRequestJson(
  ForgeRequest base,
  TimedSetlistConfig timed,
) {
  return <String, Object?>{
    ...base.toJson(),
    ...timed.toForgeJsonPatch(),
  };
}

/// Convenience extension to attach [TimedSetlistConfig] to any [ForgeRequest].
extension TimedForgeRequestBuilder on ForgeRequest {
  JsonMap toTimedJson(TimedSetlistConfig timed) =>
      buildTimedForgeRequestJson(this, timed);
}

class TimedSetlistNotifier extends StateNotifier<TimedSetlistConfig> {
  TimedSetlistNotifier() : super(const TimedSetlistConfig());

  void setEnabled(bool enabled) {
    state = state.copyWith(enabled: enabled);
  }

  void setDurationMin(int minutes) {
    state = state.copyWith(
      enabled: true,
      durationMin: minutes,
    );
  }

  void setFrontEtaMin(int minutes) {
    state = state.copyWith(
      enabled: true,
      frontEtaMin: minutes,
    );
  }

  void reset() {
    state = const TimedSetlistConfig();
  }
}

final StateNotifierProvider<TimedSetlistNotifier, TimedSetlistConfig>
    timedSetlistConfigProvider =
    StateNotifierProvider<TimedSetlistNotifier, TimedSetlistConfig>(
  (Ref ref) => TimedSetlistNotifier(),
);
