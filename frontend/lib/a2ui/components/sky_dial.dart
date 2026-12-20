/// SkyDial — the instrument.
///
/// ## The thesis, and why this widget is shaped the way it is
///
/// BAROGROOVE's claim is not "it is 14°C so here is chill music". Anyone can
/// read a thermometer. The claim is that the *derivative* is what you feel:
/// a barometer falling three millibars in six hours is a different afternoon
/// from a barometer sitting flat at the same reading. Pressure trend is the
/// product. Everything else is supporting evidence.
///
/// So this widget does not draw nine equal spokes. It draws:
///
///   * `pressure_trend_6h` as the hero — a large signed arc, centred, with
///     the numeral set at display size and a plain-language reading. It gets
///     roughly half the visual weight of the component.
///   * The other two signed, normalised-deviation dims
///     (`pressure_norm_deviation`, `temp_norm_deviation`) as a secondary pair
///     of bipolar bars, because "unusual for here, for now" is the second-
///     order story.
///   * The remaining six magnitude dims as a quiet strip of unipolar meters.
///     Present, readable, subordinate.
///
/// A radar chart would have been easier and would have said the opposite
/// thing: that all nine dimensions matter equally. They do not.
///
/// ## Data
///
/// Bound to a SkyVector object in the data model, e.g.
/// `{"vector": {"path": "/sky"}}`. Signed dims are [-1, 1]; magnitude dims
/// are [0, 1]. Also reads `observed_at`, `stale` and `notes[]` from the same
/// object, because a stale reading that pretends to be live is a lie the
/// user cannot detect.
library;

import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../api/client.dart';
import '../../app_theme.dart';
import '../../screens/widgets/console/console_tokens.dart';
import '../../screens/widgets/console/sky_lab_api.dart';
import '../../screens/widgets/postcard_share_sheet.dart';
import '../catalog.dart';
import '../messages.dart';

/// The nine SkyVector dimensions, in the order the contract defines them.
enum SkyDim {
  pressureTrend6h('pressure_trend_6h', 'Pressure trend', '6 h', signed: true),
  pressureNormDeviation(
      'pressure_norm_deviation', 'Pressure vs normal', 'σ', signed: true),
  tempNormDeviation(
      'temp_norm_deviation', 'Temperature vs normal', 'σ', signed: true),
  sunElevation('sun_elevation', 'Sun elevation', '', signed: false),
  goldenHourProximity(
      'golden_hour_proximity', 'Golden hour', '', signed: false),
  gustVariance('gust_variance', 'Gust variance', '', signed: false),
  cloudDepth('cloud_depth', 'Cloud depth', '', signed: false),
  precipIntensity('precip_intensity', 'Precipitation', '', signed: false),
  daylightDelta('daylight_delta', 'Daylight delta', '', signed: true);

  const SkyDim(this.key, this.label, this.unit, {required this.signed});

  final String key;
  final String label;
  final String unit;

  /// Signed dims live in [-1, 1] and are drawn bipolar from a centre line.
  /// Magnitude dims live in [0, 1] and are drawn as a fill from the left.
  final bool signed;
}

/// Barometric pressure trend thresholds (hPa / 6 h) that trigger subtle
/// tactile detents when scrubbing the [SkyDialComponent].
const List<double> barometricHapticThresholds = <double>[
  -6.0,
  -3.0,
  0.0,
  3.0,
  6.0,
];

/// Maps a signed 6-hour pressure delta in hPa to a discrete detent bucket:
///
/// * `0`: `< -6` hPa
/// * `1`: `-6 <= delta < -3` hPa
/// * `2`: `-3 <= delta < 0` hPa
/// * `3`: `0 <= delta < +3` hPa
/// * `4`: `+3 <= delta < +6` hPa
/// * `5`: `>= +6` hPa
@visibleForTesting
int barometricHapticBucket(double hpaDelta) {
  if (!hpaDelta.isFinite) return 3;
  int bucket = 0;
  for (final double threshold in barometricHapticThresholds) {
    if (hpaDelta >= threshold) {
      bucket++;
    }
  }
  return bucket;
}

/// Callback used by [SkyDialComponent] to run `POST /api/sky/simulate`.
typedef SkySimulateCallback = Future<ApiResult<SkySimulationResult>> Function(
  SkySimulationRequest request,
);

class SkyDialComponent extends StatefulWidget {
  const SkyDialComponent({
    required this.node,
    this.interactiveLabEnabled = true,
    this.initiallyScrubbing = false,
    this.debounceDuration = const Duration(milliseconds: 100),
    this.onSimulate,
    this.onOpenPostcard,
    super.key,
  });

  final A2uiNode node;

  /// Enables the interactive "What-If Sky Lab" scrubbing controls and direct
  /// horizontal drag on the pressure trend arc.
  final bool interactiveLabEnabled;

  /// When true, the What-If Sky Lab slider panel starts expanded.
  final bool initiallyScrubbing;

  /// Debounce window for `POST /api/sky/simulate` calls (contract: `<= 120ms`).
  final Duration debounceDuration;

  /// Optional simulator override for deterministic offline testing.
  final SkySimulateCallback? onSimulate;

  /// Optional postcard share callback override.
  final void Function(SkySimulationRequest request)? onOpenPostcard;

  @override
  State<SkyDialComponent> createState() => _SkyDialComponentState();
}

class _SkyDialComponentState extends State<SkyDialComponent> {
  bool _labOpen = false;
  double? _scrubPressureTrend6h;
  double? _scrubGoldenHour;
  double? _scrubGustVariance;

  Timer? _debounceTimer;
  int _requestSeq = 0;
  int? _lastHapticBucket;
  bool _simulating = false;
  SkySimulationResult? _simulation;
  String? _simulationError;

  @override
  void initState() {
    super.initState();
    _labOpen = widget.initiallyScrubbing;
  }

  @override
  void dispose() {
    _debounceTimer?.cancel();
    super.dispose();
  }

  bool get _hasScrubOverrides =>
      _scrubPressureTrend6h != null ||
      _scrubGoldenHour != null ||
      _scrubGustVariance != null;

  double _boundDim(JsonMap vector, SkyDim d) =>
      (asDoubleOrNull(vector[d.key]) ?? 0).clamp(d.signed ? -1.0 : 0.0, 1.0);

  double _effectiveDim(JsonMap vector, SkyDim d) {
    return switch (d) {
      SkyDim.pressureTrend6h =>
        _scrubPressureTrend6h ?? _boundDim(vector, SkyDim.pressureTrend6h),
      SkyDim.goldenHourProximity =>
        _scrubGoldenHour ?? _boundDim(vector, SkyDim.goldenHourProximity),
      SkyDim.gustVariance =>
        _scrubGustVariance ?? _boundDim(vector, SkyDim.gustVariance),
      _ => _boundDim(vector, d),
    };
  }

  SkySimulationRequest _buildRequest(JsonMap vector) {
    final Map<String, double> baseSky = <String, double>{
      for (final SkyDim d in SkyDim.values) d.key: _boundDim(vector, d),
    };
    return SkySimulationRequest(
      sky: baseSky,
      pressureTrend6h: _effectiveDim(vector, SkyDim.pressureTrend6h),
      goldenHourProximity: _effectiveDim(vector, SkyDim.goldenHourProximity),
      gustVariance: _effectiveDim(vector, SkyDim.gustVariance),
    );
  }

  void _scheduleSimulation(JsonMap vector) {
    _debounceTimer?.cancel();
    final Duration delay = widget.debounceDuration >
            const Duration(milliseconds: 120)
        ? const Duration(milliseconds: 120)
        : widget.debounceDuration;
    _debounceTimer = Timer(delay, () {
      unawaited(_runSimulation(_buildRequest(vector)));
    });
  }

  Future<void> _runSimulation(SkySimulationRequest request) async {
    final int seq = ++_requestSeq;
    if (mounted) {
      setState(() {
        _simulating = true;
        _simulationError = null;
      });
    }

    final SkySimulateCallback runner =
        widget.onSimulate ?? SkyLabApi.shared.simulate;
    final ApiResult<SkySimulationResult> result = await runner(request);
    if (!mounted || seq != _requestSeq) return;

    result.when(
      ok: (SkySimulationResult sim) {
        setState(() {
          _simulation = sim;
          _simulating = false;
          _simulationError = null;
        });
      },
      failed: (ApiFailure<SkySimulationResult> failure) {
        setState(() {
          _simulating = false;
          _simulationError = failure.message;
        });
      },
    );
  }

  void _onScrubPressureHpa(JsonMap vector, double hpa) {
    final double clampedHpa = hpa.clamp(-12.0, 12.0);
    final int currentBucket = barometricHapticBucket(
      SkySimulationRequest.normalizedTrendToHpa(
        _effectiveDim(vector, SkyDim.pressureTrend6h),
      ),
    );
    _lastHapticBucket ??= currentBucket;
    final int nextBucket = barometricHapticBucket(clampedHpa);
    if (nextBucket != _lastHapticBucket) {
      _lastHapticBucket = nextBucket;
      unawaited(HapticFeedback.selectionClick());
    }
    final double normalized =
        SkySimulationRequest.hpaToNormalizedTrend(clampedHpa);
    setState(() {
      _labOpen = true;
      _scrubPressureTrend6h = normalized;
    });
    _scheduleSimulation(vector);
  }

  void _onScrubGoldenHour(JsonMap vector, double value) {
    setState(() {
      _labOpen = true;
      _scrubGoldenHour = value.clamp(0.0, 1.0);
    });
    _scheduleSimulation(vector);
  }

  void _onScrubGustVariance(JsonMap vector, double value) {
    setState(() {
      _labOpen = true;
      _scrubGustVariance = value.clamp(0.0, 1.0);
    });
    _scheduleSimulation(vector);
  }

  void _resetScrub() {
    _debounceTimer?.cancel();
    _requestSeq++;
    _lastHapticBucket = null;
    setState(() {
      _scrubPressureTrend6h = null;
      _scrubGoldenHour = null;
      _scrubGustVariance = null;
      _simulating = false;
      _simulation = null;
      _simulationError = null;
    });
  }

  void _openPostcard(JsonMap vector) {
    final SkySimulationRequest request = _buildRequest(vector);
    if (widget.onOpenPostcard != null) {
      widget.onOpenPostcard!(request);
      return;
    }
    unawaited(
      showPostcardShareSheet(
        context,
        simulationRequest: request,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    // The server binds one object; we read the nine floats out of it. Reading
    // a whole object rather than nine separate bindings keeps the wire
    // payload sane and means one updateDataModel on /sky refreshes the dial.
    final JsonMap? vector = widget.node.map('vector') ?? widget.node.map('sky');
    if (vector == null) {
      return A2uiPlaceholder.binding(
        componentId: widget.node.id,
        detail: 'no SkyVector bound to "vector"',
      );
    }

    double dim(SkyDim d) => _effectiveDim(vector, d);

    final bool stale = asBoolOrNull(vector['stale']) ?? false;
    final String? observedAt = asStringOrNull(vector['observed_at']);
    final List<String> notes = asStringList(vector['notes']);

    final ColorScheme colors = widget.node.colors;
    final TextTheme text = widget.node.text;
    final String title = widget.node.stringOr('title', 'SKY READING');
    final double trendVal = dim(SkyDim.pressureTrend6h);
    final double goldenHourVal = dim(SkyDim.goldenHourProximity);
    final double gustVal = dim(SkyDim.gustVariance);

    return Semantics(
      container: true,
      label: '$title instrument',
      value: 'Six-hour pressure trend ${_PressureTrendHero._reading(trendVal)} '
          '(${_PressureTrendHero._signed(trendVal)} normalised)'
          '${stale ? ", stale observation" : ""}',
      child: Card(
        child: Padding(
          padding: const EdgeInsets.all(BgSpace.xl),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Row(
                crossAxisAlignment: CrossAxisAlignment.center,
                children: <Widget>[
                  Expanded(
                    child: Semantics(
                      header: true,
                      child: Text(
                        title,
                        style: text.labelSmall,
                      ),
                    ),
                  ),
                  if (stale) const _StaleBadge(),
                  if (widget.interactiveLabEnabled) ...<Widget>[
                    const SizedBox(width: BgSpace.xs),
                    Semantics(
                      button: true,
                      toggled: _labOpen,
                      label: _labOpen
                          ? 'Hide What-If Sky Lab sliders'
                          : 'Open What-If Sky Lab sliders',
                      child: TextButton.icon(
                        key: ForgeKeys.skyLabToggle,
                        onPressed: () => setState(() => _labOpen = !_labOpen),
                        style: TextButton.styleFrom(
                          minimumSize: const Size(48, 48),
                          padding: const EdgeInsets.symmetric(
                            horizontal: BgSpace.sm,
                          ),
                        ),
                        icon: Icon(
                          _labOpen ? Icons.tune : Icons.science_outlined,
                          size: BgIcon.inline,
                        ),
                        label: Text(_labOpen ? 'Hide Lab' : 'What-If Lab'),
                      ),
                    ),
                    Semantics(
                      button: true,
                      label: 'Share SVG barograph postcard',
                      child: Tooltip(
                        message: 'Share SVG barograph postcard',
                        child: IconButton(
                          key: ForgeKeys.skyLabPostcardButton,
                          onPressed: () => _openPostcard(vector),
                          constraints: const BoxConstraints(
                            minWidth: 48,
                            minHeight: 48,
                          ),
                          icon: Icon(
                            Icons.ios_share_rounded,
                            size: BgIcon.chrome,
                            color: colors.onSurface,
                          ),
                        ),
                      ),
                    ),
                  ],
                ],
              ),
              const SizedBox(height: BgSpace.lg),

              // --- HERO: the derivative -------------------------------------
              _PressureTrendHero(
                value: trendVal,
                observedAt: observedAt,
                onHorizontalScrub: widget.interactiveLabEnabled
                    ? (double deltaNorm) {
                        final double nextNorm =
                            (trendVal + deltaNorm).clamp(-1.0, 1.0);
                        _onScrubPressureHpa(
                          vector,
                          SkySimulationRequest.normalizedTrendToHpa(nextNorm),
                        );
                      }
                    : null,
              ),

              if (widget.interactiveLabEnabled && _labOpen) ...<Widget>[
                const SizedBox(height: BgSpace.lg),
                _WhatIfSkyLabPanel(
                  pressureHpa:
                      SkySimulationRequest.normalizedTrendToHpa(trendVal),
                  goldenHour: goldenHourVal,
                  gustVariance: gustVal,
                  hasOverrides: _hasScrubOverrides,
                  simulating: _simulating,
                  simulation: _simulation,
                  error: _simulationError,
                  onPressureHpaChanged: (double hpa) =>
                      _onScrubPressureHpa(vector, hpa),
                  onGoldenHourChanged: (double v) =>
                      _onScrubGoldenHour(vector, v),
                  onGustVarianceChanged: (double v) =>
                      _onScrubGustVariance(vector, v),
                  onReset: _resetScrub,
                  onSharePostcard: () => _openPostcard(vector),
                ),
              ],

              const SizedBox(height: BgSpace.xl),
              Divider(color: colors.outlineVariant),
              const SizedBox(height: BgSpace.lg),

              // --- SECONDARY: the two normalised deviations -----------------
              Text('DEVIATION FROM NORMAL', style: text.labelSmall),
              const SizedBox(height: BgSpace.md),
              RepaintBoundary(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    _BipolarBar(
                      label: SkyDim.pressureNormDeviation.label,
                      value: dim(SkyDim.pressureNormDeviation),
                      unit: SkyDim.pressureNormDeviation.unit,
                      emphasis: 0.75,
                    ),
                    const SizedBox(height: BgSpace.md),
                    _BipolarBar(
                      label: SkyDim.tempNormDeviation.label,
                      value: dim(SkyDim.tempNormDeviation),
                      unit: SkyDim.tempNormDeviation.unit,
                      emphasis: 0.75,
                    ),
                  ],
                ),
              ),

              const SizedBox(height: BgSpace.xl),

              // --- TERTIARY: the magnitude strip ----------------------------
              Text('CONDITIONS', style: text.labelSmall),
              const SizedBox(height: BgSpace.md),
              RepaintBoundary(
                child: LayoutBuilder(
                  builder: (BuildContext context, BoxConstraints constraints) {
                    // Two columns above 520 logical pixels; one below. The strip
                    // is subordinate, so it may reflow freely.
                    final int columns = constraints.maxWidth >= 520 ? 2 : 1;
                    const List<SkyDim> magnitudes = <SkyDim>[
                      SkyDim.sunElevation,
                      SkyDim.goldenHourProximity,
                      SkyDim.gustVariance,
                      SkyDim.cloudDepth,
                      SkyDim.precipIntensity,
                      SkyDim.daylightDelta,
                    ];
                    final double itemWidth = columns == 1
                        ? constraints.maxWidth
                        : (constraints.maxWidth - BgSpace.xl) / 2;
                    return Wrap(
                      spacing: BgSpace.xl,
                      runSpacing: BgSpace.md,
                      children: <Widget>[
                        for (final SkyDim d in magnitudes)
                          SizedBox(
                            width: itemWidth,
                            child: d.signed
                                ? _BipolarBar(
                                    label: d.label,
                                    value: dim(d),
                                    unit: d.unit,
                                    emphasis: 0.45,
                                  )
                                : _MagnitudeMeter(
                                    label: d.label,
                                    value: dim(d),
                                  ),
                          ),
                      ],
                    );
                  },
                ),
              ),

              if (notes.isNotEmpty) ...<Widget>[
                const SizedBox(height: BgSpace.lg),
                Divider(color: colors.outlineVariant),
                const SizedBox(height: BgSpace.md),
                for (final String note in notes)
                  Padding(
                    padding: const EdgeInsets.only(bottom: BgSpace.xs),
                    child: Semantics(
                      label: 'Sky observation note: $note',
                      child: Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: <Widget>[
                          Padding(
                            padding: const EdgeInsets.only(
                                top: 5, right: BgSpace.sm),
                            child: Container(
                              width: 3,
                              height: 3,
                              decoration: BoxDecoration(
                                color: colors.onSurfaceVariant,
                                shape: BoxShape.circle,
                              ),
                            ),
                          ),
                          Expanded(child: Text(note, style: text.bodySmall)),
                        ],
                      ),
                    ),
                  ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

// ===========================================================================
// The hero
// ===========================================================================

/// `pressure_trend_6h`, drawn as a signed arc with the numeral inside.
///
/// The arc sweeps left of centre for falling and right for rising, over a
/// 240° span. Falling pressure gets the sky blue (weather coming in); rising
/// gets the gold (settling). Flat gets slate. Colour is doing semantic work
/// here, which is why it is the one place gold is allowed to be large.
class _PressureTrendHero extends StatelessWidget {
  const _PressureTrendHero({
    required this.value,
    this.observedAt,
    this.onHorizontalScrub,
  });

  /// Normalised trend in [-1, 1]. Negative is falling.
  final double value;
  final String? observedAt;

  /// Optional horizontal drag scrub delta (in normalised `[-1, 1]` units).
  final ValueChanged<double>? onHorizontalScrub;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final Color tone = _toneFor(value, colors);

    final bool narrow = MediaQuery.sizeOf(context).width < 460;
    final double dialSize = narrow ? 108 : 132;
    final String reading = _reading(value);
    final String signedValue = _signed(value);
    final String gloss = _gloss(value);

    return Semantics(
      container: true,
      label: 'Six hour barometric pressure trend',
      value: '$reading, $signedValue normalised'
          '${observedAt != null ? ", observed $observedAt" : ""}',
      hint: gloss,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.center,
        children: <Widget>[
          RepaintBoundary(
            child: Semantics(
              label: 'Pressure trend gauge arc',
              value: '$reading ($signedValue)',
              hint: onHorizontalScrub == null
                  ? null
                  : 'Drag left or right to scrub six hour pressure trend',
              excludeSemantics: true,
              child: Tooltip(
                message: '6h barometric derivative: $reading ($signedValue)',
                child: GestureDetector(
                  behavior: HitTestBehavior.opaque,
                  onHorizontalDragUpdate: onHorizontalScrub == null
                      ? null
                      : (DragUpdateDetails details) {
                          onHorizontalScrub!(details.delta.dx / dialSize);
                        },
                  child: SizedBox(
                    width: dialSize,
                    height: dialSize,
                    child: CustomPaint(
                      isComplex: true,
                      painter: _TrendArcPainter(
                        value: value,
                        track: colors.outlineVariant,
                        tone: tone,
                      ),
                      child: Center(
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: <Widget>[
                            Icon(
                              value.abs() < 0.05
                                  ? Icons.remove
                                  : value < 0
                                      ? Icons.south_east
                                      : Icons.north_east,
                              size: narrow ? 18 : 20,
                              color: tone,
                            ),
                            const SizedBox(height: 2),
                            Text(
                              signedValue,
                              style: (narrow
                                      ? text.titleLarge
                                      : text.headlineMedium)
                                  ?.copyWith(
                                color: tone,
                                fontFeatures: const <FontFeature>[
                                  FontFeature.tabularFigures(),
                                ],
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
          SizedBox(width: narrow ? BgSpace.md : BgSpace.xl),
          Expanded(
            child: ExcludeSemantics(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  Text('PRESSURE TREND · 6 H', style: text.labelSmall),
                  const SizedBox(height: BgSpace.xs),
                  Text(reading, style: text.headlineSmall),
                  const SizedBox(height: BgSpace.sm),
                  Text(
                    gloss,
                    style: text.bodyMedium?.copyWith(
                      color: colors.onSurfaceVariant,
                    ),
                  ),
                  if (observedAt != null) ...<Widget>[
                    const SizedBox(height: BgSpace.sm),
                    Text('Observed $observedAt', style: text.bodySmall),
                  ],
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }

  static Color _toneFor(double v, ColorScheme colors) {
    if (v.abs() < 0.05) return BgPalette.slate500;
    return v < 0 ? colors.primary : BgPalette.gold600;
  }

  static String _signed(double v) {
    if (v == 0) return '0.00';
    return '${v > 0 ? '+' : '−'}${v.abs().toStringAsFixed(2)}';
  }

  /// Plain language, no adjectives we cannot defend.
  static String _reading(double v) {
    final double a = v.abs();
    if (a < 0.05) return 'Steady';
    final String direction = v < 0 ? 'Falling' : 'Rising';
    if (a < 0.25) return '$direction slowly';
    if (a < 0.6) return direction;
    return '$direction sharply';
  }

  static String _gloss(double v) {
    final double a = v.abs();
    if (a < 0.05) return 'Nothing is moving. The sky is not making an argument.';
    if (v < 0) {
      return a < 0.6
          ? 'Weather is on its way in. The set leans darker and wetter.'
          : 'A front is closing fast. Expect the set to get urgent.';
    }
    return a < 0.6
        ? 'The air is settling. The set opens out.'
        : 'Clearing hard. The set gets bright and wide.';
  }
}

/// Paints a 240° arc, filled from centre outward in the direction of the sign.
class _TrendArcPainter extends CustomPainter {
  const _TrendArcPainter({
    required this.value,
    required this.track,
    required this.tone,
  });

  final double value;
  final Color track;
  final Color tone;

  static const double _sweep = 240 * math.pi / 180;
  // Start at the bottom-left of the gap so the arc reads like a gauge.
  static const double _start = math.pi / 2 + (math.pi - _sweep / 2) * -1;

  @override
  void paint(Canvas canvas, Size size) {
    final Rect rect = Offset.zero & size;
    const double stroke = 10;
    final Rect arcRect = rect.deflate(stroke / 2 + 2);

    final Paint trackPaint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = stroke
      ..strokeCap = StrokeCap.round
      ..color = track;

    canvas.drawArc(arcRect, _start, _sweep, false, trackPaint);

    // Centre tick: the zero line. Without it a filled arc is ambiguous.
    const double mid = _start + _sweep / 2;
    final Paint tickPaint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 2
      ..color = track;
    final Offset centre = arcRect.center;
    final double r = arcRect.width / 2;
    canvas.drawLine(
      centre +
          Offset(math.cos(mid) * (r - stroke), math.sin(mid) * (r - stroke)),
      centre +
          Offset(
              math.cos(mid) * (r + stroke / 2), math.sin(mid) * (r + stroke / 2)),
      tickPaint,
    );

    if (value.abs() < 0.005) return;

    final Paint valuePaint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = stroke
      ..strokeCap = StrokeCap.round
      ..color = tone;

    const double half = _sweep / 2;
    final double magnitude = value.abs().clamp(0.0, 1.0) * half;
    if (value < 0) {
      canvas.drawArc(arcRect, mid - magnitude, magnitude, false, valuePaint);
    } else {
      canvas.drawArc(arcRect, mid, magnitude, false, valuePaint);
    }
  }

  @override
  bool shouldRepaint(_TrendArcPainter old) =>
      old.value != value || old.tone != tone || old.track != track;
}

// ===========================================================================
// Secondary and tertiary readouts
// ===========================================================================

/// A bipolar bar for a signed dimension: fills left or right of a centre rule.
class _BipolarBar extends StatelessWidget {
  const _BipolarBar({
    required this.label,
    required this.value,
    required this.emphasis,
    this.unit = '',
  });

  final String label;
  final double value;
  final String unit;

  /// 0..1 — scales the bar height so the visual hierarchy stays explicit.
  final double emphasis;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final double height = 6 + 4 * emphasis;
    final Color tone = value.abs() < 0.05
        ? BgPalette.slate400
        : value < 0
            ? colors.primary
            : BgPalette.gold600;
    final String formatted = value == 0
        ? '0.00'
        : '${value > 0 ? '+' : '−'}${value.abs().toStringAsFixed(2)}';
    final String directionDesc = value.abs() < 0.05
        ? 'near normal'
        : value < 0
            ? 'below normal'
            : 'above normal';

    return Semantics(
      container: true,
      label: label,
      value: '$formatted${unit.isNotEmpty ? " $unit" : ""} ($directionDesc)',
      excludeSemantics: true,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Row(
            children: <Widget>[
              Expanded(child: Text(label, style: text.bodySmall)),
              Text(
                formatted,
                style: text.bodySmall?.copyWith(
                  color: colors.onSurface,
                  fontFeatures: const <FontFeature>[
                    FontFeature.tabularFigures(),
                  ],
                ),
              ),
            ],
          ),
          const SizedBox(height: BgSpace.xs),
          LayoutBuilder(
            builder: (BuildContext context, BoxConstraints c) {
              final double half = c.maxWidth / 2;
              final double extent = half * value.abs().clamp(0.0, 1.0);
              return SizedBox(
                height: height,
                width: c.maxWidth,
                child: Stack(
                  children: <Widget>[
                    Positioned.fill(
                      child: DecoratedBox(
                        decoration: BoxDecoration(
                          color: colors.surfaceContainer,
                          borderRadius: BorderRadius.circular(height / 2),
                        ),
                      ),
                    ),
                    Positioned(
                      left: value < 0 ? half - extent : half,
                      width: math.max(extent, value.abs() < 0.005 ? 0 : 2),
                      top: 0,
                      bottom: 0,
                      child: DecoratedBox(
                        decoration: BoxDecoration(
                          color: tone,
                          borderRadius: BorderRadius.circular(height / 2),
                        ),
                      ),
                    ),
                    Positioned(
                      left: half - 0.5,
                      top: -1,
                      bottom: -1,
                      width: 1,
                      child: ColoredBox(color: colors.outline),
                    ),
                  ],
                ),
              );
            },
          ),
        ],
      ),
    );
  }
}

/// A unipolar meter for a magnitude dimension. Quiet by construction.
class _MagnitudeMeter extends StatelessWidget {
  const _MagnitudeMeter({required this.label, required this.value});

  final String label;
  final double value;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final int pct = (value.clamp(0.0, 1.0) * 100).round();

    return Semantics(
      container: true,
      label: label,
      value: '$pct percent',
      excludeSemantics: true,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Row(
            children: <Widget>[
              Expanded(child: Text(label, style: text.bodySmall)),
              Text(
                '$pct',
                style: text.bodySmall?.copyWith(
                  fontFeatures: const <FontFeature>[
                    FontFeature.tabularFigures(),
                  ],
                ),
              ),
            ],
          ),
          const SizedBox(height: BgSpace.xs),
          ClipRRect(
            borderRadius: BorderRadius.circular(3),
            child: LinearProgressIndicator(
              value: value.clamp(0.0, 1.0),
              minHeight: 5,
              backgroundColor: colors.surfaceContainer,
              valueColor:
                  const AlwaysStoppedAnimation<Color>(BgPalette.slate500),
            ),
          ),
        ],
      ),
    );
  }
}

/// Shown when the upstream observation is old. We say so rather than quietly
/// serving yesterday's sky.
class _StaleBadge extends StatelessWidget {
  const _StaleBadge();

  @override
  Widget build(BuildContext context) {
    return Semantics(
      container: true,
      label: 'Stale weather observation warning',
      hint: 'The upstream observation is older than the freshness window.',
      child: Tooltip(
        message: 'The upstream observation is older than the freshness window. '
            'The forge still runs, but the reading may not match your window.',
        child: Container(
          padding:
              const EdgeInsets.symmetric(horizontal: BgSpace.sm, vertical: 3),
          decoration: BoxDecoration(
            color: BgPalette.gold50,
            borderRadius: BgSpace.brSm,
            border: Border.all(color: BgPalette.gold300),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              const Icon(Icons.schedule, size: 13, color: BgPalette.gold600),
              const SizedBox(width: 4),
              Text(
                'STALE',
                style: Theme.of(context)
                    .textTheme
                    .labelSmall
                    ?.copyWith(color: BgPalette.gold600),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

// ===========================================================================
// Interactive "What-If Sky Lab" panel
// ===========================================================================

class _WhatIfSkyLabPanel extends StatelessWidget {
  const _WhatIfSkyLabPanel({
    required this.pressureHpa,
    required this.goldenHour,
    required this.gustVariance,
    required this.hasOverrides,
    required this.simulating,
    required this.simulation,
    required this.error,
    required this.onPressureHpaChanged,
    required this.onGoldenHourChanged,
    required this.onGustVarianceChanged,
    required this.onReset,
    required this.onSharePostcard,
  });

  final double pressureHpa;
  final double goldenHour;
  final double gustVariance;
  final bool hasOverrides;
  final bool simulating;
  final SkySimulationResult? simulation;
  final String? error;
  final ValueChanged<double> onPressureHpaChanged;
  final ValueChanged<double> onGoldenHourChanged;
  final ValueChanged<double> onGustVarianceChanged;
  final VoidCallback onReset;
  final VoidCallback onSharePostcard;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final String hpaLabel = pressureHpa.abs() < 0.05
        ? '0.0 hPa'
        : '${pressureHpa > 0 ? '+' : '−'}${pressureHpa.abs().toStringAsFixed(1)} hPa';

    return Semantics(
      container: true,
      label: 'What-If Sky Lab counterfactual controls',
      child: Container(
        key: ForgeKeys.skyLabPanel,
        padding: const EdgeInsets.all(BgSpace.md),
        decoration: BoxDecoration(
          color: colors.surfaceContainerLow,
          borderRadius: BgSpace.br,
          border: Border.all(color: colors.outlineVariant),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    'WHAT-IF SKY LAB',
                    style: text.labelSmall?.copyWith(
                      color: colors.onSurfaceVariant,
                    ),
                  ),
                ),
                if (simulating)
                  SizedBox(
                    width: 14,
                    height: 14,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: colors.primary,
                    ),
                  ),
                if (hasOverrides) ...<Widget>[
                  const SizedBox(width: BgSpace.xs),
                  Semantics(
                    button: true,
                    label: 'Reset Sky Lab sliders to live sky reading',
                    child: TextButton(
                      key: ForgeKeys.skyLabResetButton,
                      onPressed: onReset,
                      style: TextButton.styleFrom(
                        minimumSize: const Size(48, 48),
                      ),
                      child: const Text('Reset'),
                    ),
                  ),
                ],
              ],
            ),
            const SizedBox(height: BgSpace.xs),
            _SkyLabSlider(
              sliderKey: ForgeKeys.skyLabPressureSlider,
              label: 'Pressure trend (6h)',
              valueText: hpaLabel,
              value: pressureHpa.clamp(-12.0, 12.0),
              min: -12.0,
              max: 12.0,
              divisions: 48,
              onChanged: onPressureHpaChanged,
            ),
            _SkyLabSlider(
              sliderKey: ForgeKeys.skyLabGoldenHourSlider,
              label: 'Golden hour proximity',
              valueText: '${(goldenHour.clamp(0.0, 1.0) * 100).round()}%',
              value: goldenHour.clamp(0.0, 1.0),
              min: 0.0,
              max: 1.0,
              divisions: 20,
              onChanged: onGoldenHourChanged,
            ),
            _SkyLabSlider(
              sliderKey: ForgeKeys.skyLabGustSlider,
              label: 'Gust variance',
              valueText: '${(gustVariance.clamp(0.0, 1.0) * 100).round()}%',
              value: gustVariance.clamp(0.0, 1.0),
              min: 0.0,
              max: 1.0,
              divisions: 20,
              onChanged: onGustVarianceChanged,
            ),
            if (error != null) ...<Widget>[
              const SizedBox(height: BgSpace.xs),
              Text(
                error!,
                style: text.bodySmall?.copyWith(color: colors.error),
              ),
            ],
            if (simulation != null) ...<Widget>[
              const SizedBox(height: BgSpace.sm),
              _SimulationPreviewCard(
                simulation: simulation!,
                onSharePostcard: onSharePostcard,
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _SkyLabSlider extends StatelessWidget {
  const _SkyLabSlider({
    required this.sliderKey,
    required this.label,
    required this.valueText,
    required this.value,
    required this.min,
    required this.max,
    required this.divisions,
    required this.onChanged,
  });

  final Key sliderKey;
  final String label;
  final String valueText;
  final double value;
  final double min;
  final double max;
  final int divisions;
  final ValueChanged<double> onChanged;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Row(
          children: <Widget>[
            Expanded(
              child: Text(
                label,
                style: text.bodySmall?.copyWith(color: colors.onSurface),
              ),
            ),
            Text(
              valueText,
              style: text.labelMedium?.copyWith(
                color: colors.primary,
                fontFeatures: const <FontFeature>[
                  FontFeature.tabularFigures(),
                ],
              ),
            ),
          ],
        ),
        SizedBox(
          height: 48,
          child: Semantics(
            slider: true,
            label: label,
            value: valueText,
            child: Slider(
              key: sliderKey,
              value: value,
              min: min,
              max: max,
              divisions: divisions,
              onChanged: onChanged,
            ),
          ),
        ),
      ],
    );
  }
}

class _SimulationPreviewCard extends StatelessWidget {
  const _SimulationPreviewCard({
    required this.simulation,
    required this.onSharePostcard,
  });

  final SkySimulationResult simulation;
  final VoidCallback onSharePostcard;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final SkyTransferAttribution? top = simulation.topAttribution;
    final double energy = (simulation.sonic['energy'] ?? 0.0).clamp(0.0, 1.0);
    final double valence = (simulation.sonic['valence'] ?? 0.0).clamp(0.0, 1.0);
    final double dance =
        (simulation.sonic['danceability'] ?? 0.0).clamp(0.0, 1.0);
    final double acoustic =
        (simulation.sonic['acousticness'] ?? 0.0).clamp(0.0, 1.0);

    return Semantics(
      container: true,
      label: 'Live simulated sonic target preview',
      value: '${simulation.bpm.toStringAsFixed(1)} BPM, '
          'arc ${simulation.arc.name}, '
          'suggested theme ${simulation.suggestedTheme.name}',
      child: Container(
        key: ForgeKeys.skyLabPreview,
        padding: const EdgeInsets.all(BgSpace.md),
        decoration: BoxDecoration(
          color: colors.surface,
          borderRadius: BgSpace.brSm,
          border: Border.all(color: colors.outlineVariant),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Wrap(
              spacing: BgSpace.sm,
              runSpacing: BgSpace.xs,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: <Widget>[
                Text(
                  '${simulation.bpm.toStringAsFixed(1)} BPM',
                  style: text.titleMedium?.copyWith(
                    color: colors.primary,
                    fontFeatures: const <FontFeature>[
                      FontFeature.tabularFigures(),
                    ],
                  ),
                ),
                Chip(
                  visualDensity: VisualDensity.compact,
                  label: Text('Arc: ${simulation.arc.name}'),
                ),
                if (simulation.suggestedTheme.name.isNotEmpty)
                  Chip(
                    visualDensity: VisualDensity.compact,
                    label: Text(
                      'Theme: ${simulation.suggestedTheme.name}',
                    ),
                  ),
              ],
            ),
            if (simulation.arc.curve.length >= 2) ...<Widget>[
              const SizedBox(height: BgSpace.sm),
              RepaintBoundary(
                child: Semantics(
                  label: 'Simulated arc shape ${simulation.arc.name}',
                  excludeSemantics: true,
                  child: SizedBox(
                    height: 32,
                    width: double.infinity,
                    child: CustomPaint(
                      painter: _ArcCurvePreviewPainter(
                        curve: simulation.arc.curve,
                        strokeColor: colors.primary,
                        baselineColor: colors.outlineVariant,
                      ),
                    ),
                  ),
                ),
              ),
            ],
            const SizedBox(height: BgSpace.sm),
            Wrap(
              spacing: BgSpace.md,
              runSpacing: BgSpace.xs,
              children: <Widget>[
                _SonicStat(label: 'ENERGY', value: energy),
                _SonicStat(label: 'VALENCE', value: valence),
                _SonicStat(label: 'DANCE', value: dance),
                _SonicStat(label: 'ACOUSTIC', value: acoustic),
              ],
            ),
            if (top != null) ...<Widget>[
              const SizedBox(height: BgSpace.sm),
              Text(
                'Top driver: ${top.skyDim} → ${top.sonicDim} '
                '(${top.contribution >= 0 ? '+' : '−'}${top.contribution.abs().toStringAsFixed(2)})'
                '${top.note.isNotEmpty ? ' · ${top.note}' : ''}',
                style: text.bodySmall?.copyWith(
                  color: colors.onSurfaceVariant,
                ),
              ),
            ],
            const SizedBox(height: BgSpace.sm),
            Align(
              alignment: Alignment.centerRight,
              child: Semantics(
                button: true,
                label: 'Export simulated sky as SVG barograph postcard',
                child: OutlinedButton.icon(
                  onPressed: onSharePostcard,
                  style: OutlinedButton.styleFrom(
                    minimumSize: const Size(48, 48),
                  ),
                  icon: const Icon(
                    Icons.ios_share_rounded,
                    size: BgIcon.inline,
                  ),
                  label: const Text('Export SVG Postcard'),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _SonicStat extends StatelessWidget {
  const _SonicStat({required this.label, required this.value});

  final String label;
  final double value;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Text(
          label,
          style: text.labelSmall?.copyWith(color: colors.onSurfaceVariant),
        ),
        const SizedBox(width: BgSpace.xs),
        Text(
          '${(value * 100).round()}%',
          style: text.labelMedium?.copyWith(
            color: colors.onSurface,
            fontFeatures: const <FontFeature>[FontFeature.tabularFigures()],
          ),
        ),
      ],
    );
  }
}

class _ArcCurvePreviewPainter extends CustomPainter {
  const _ArcCurvePreviewPainter({
    required this.curve,
    required this.strokeColor,
    required this.baselineColor,
  });

  final List<double> curve;
  final Color strokeColor;
  final Color baselineColor;

  @override
  void paint(Canvas canvas, Size size) {
    if (curve.length < 2) return;
    final Paint base = Paint()
      ..color = baselineColor
      ..strokeWidth = 1;
    canvas.drawLine(
      Offset(0, size.height - 2),
      Offset(size.width, size.height - 2),
      base,
    );

    final Path path = Path();
    for (int i = 0; i < curve.length; i++) {
      final double x = (i / (curve.length - 1)) * size.width;
      final double y =
          size.height - 4 - curve[i].clamp(0.0, 1.0) * (size.height - 8);
      if (i == 0) {
        path.moveTo(x, y);
      } else {
        path.lineTo(x, y);
      }
    }
    final Paint line = Paint()
      ..color = strokeColor
      ..strokeWidth = 2
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;
    canvas.drawPath(path, line);
  }

  @override
  bool shouldRepaint(_ArcCurvePreviewPainter old) =>
      old.curve != curve ||
      old.strokeColor != strokeColor ||
      old.baselineColor != baselineColor;
}
