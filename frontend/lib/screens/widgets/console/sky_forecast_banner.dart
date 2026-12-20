/// "Storm Approaching" 3h/6h barometric forecast lookahead banner.
///
/// Surfaces `GET /api/sky/forecast` classification (`front_approaching`,
/// `clearing_ridge`, `steady`) alongside projected 6h BPM and valence deltas,
/// plus a compact barograph trajectory sparkline isolated in a
/// [RepaintBoundary].
library;

import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../../app_theme.dart';
import 'console_tokens.dart';
import 'sky_lab_api.dart';

class SkyForecastBanner extends StatelessWidget {
  const SkyForecastBanner({
    required this.forecast,
    this.onSharePostcard,
    super.key,
  });

  final SkyForecastResult forecast;

  /// Optional 1-tap callback to open the SVG barograph postcard sheet.
  final VoidCallback? onSharePostcard;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final bool isDark = Theme.of(context).brightness == Brightness.dark;

    final _BannerStyle style = _styleFor(
      forecast.classification,
      colors: colors,
      isDark: isDark,
    );
    final String bpmDeltaStr = _signedDelta(forecast.bpmDelta, decimals: 1);
    final String valenceDeltaStr =
        _signedDelta(forecast.valenceDelta, decimals: 2);
    final String slopeStr =
        '${_signedDelta(forecast.pressureSlope6h, decimals: 1)} hPa/${forecast.horizonHours}h';

    return Semantics(
      container: true,
      label: 'Forecast lookahead: ${forecast.classification.label}',
      value: 'Projected ${forecast.horizonHours} hour shift: '
          '$bpmDeltaStr BPM, $valenceDeltaStr valence, $slopeStr. '
          '${forecast.note}',
      child: Container(
        key: ForgeKeys.forecastBanner,
        padding: const EdgeInsets.all(BgSpace.md),
        decoration: BoxDecoration(
          color: style.background,
          borderRadius: BgSpace.br,
          border: Border.all(color: style.border),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Row(
              crossAxisAlignment: CrossAxisAlignment.center,
              children: <Widget>[
                Icon(
                  style.icon,
                  size: BgIcon.inline,
                  color: style.accent,
                ),
                const SizedBox(width: BgSpace.sm),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Row(
                        children: <Widget>[
                          Flexible(
                            child: Text(
                              forecast.classification.label,
                              style: text.titleSmall?.copyWith(
                                color: style.foreground,
                              ),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                          const SizedBox(width: BgSpace.sm),
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: BgSpace.xs + 2,
                              vertical: 2,
                            ),
                            decoration: BoxDecoration(
                              color: colors.surface,
                              borderRadius: BgSpace.brSm,
                              border: Border.all(color: colors.outlineVariant),
                            ),
                            child: Text(
                              '${forecast.horizonHours}H LOOKAHEAD',
                              style: text.labelSmall?.copyWith(
                                color: colors.onSurfaceVariant,
                              ),
                            ),
                          ),
                        ],
                      ),
                      if (forecast.note.isNotEmpty) ...<Widget>[
                        const SizedBox(height: BgSpace.xxs),
                        Text(
                          forecast.note,
                          style: text.bodySmall?.copyWith(
                            color: colors.onSurfaceVariant,
                          ),
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ],
                    ],
                  ),
                ),
                if (forecast.trajectory.length >= 2) ...<Widget>[
                  const SizedBox(width: BgSpace.sm),
                  RepaintBoundary(
                    child: Semantics(
                      label: 'Barometric pressure trajectory sparkline',
                      excludeSemantics: true,
                      child: SizedBox(
                        width: 72,
                        height: 28,
                        child: CustomPaint(
                          painter: _ForecastSparklinePainter(
                            points: forecast.trajectory,
                            strokeColor: style.accent,
                            baselineColor: colors.outlineVariant,
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
                if (onSharePostcard != null) ...<Widget>[
                  const SizedBox(width: BgSpace.xs),
                  Semantics(
                    button: true,
                    label: 'Share SVG barograph postcard',
                    child: Tooltip(
                      message: 'Share SVG barograph postcard',
                      child: IconButton(
                        onPressed: onSharePostcard,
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
            const SizedBox(height: BgSpace.sm),
            Wrap(
              spacing: BgSpace.md,
              runSpacing: BgSpace.xs,
              children: <Widget>[
                _DeltaPill(
                  label: '6H BPM',
                  value: '$bpmDeltaStr BPM',
                  accent: style.accent,
                ),
                _DeltaPill(
                  label: '6H VALENCE',
                  value: valenceDeltaStr,
                  accent: style.accent,
                ),
                _DeltaPill(
                  label: 'SLOPE',
                  value: slopeStr,
                  accent: colors.onSurfaceVariant,
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  static String _signedDelta(double value, {required int decimals}) {
    if (value.abs() < 0.0005) {
      return '0.${'0' * decimals}';
    }
    final String sign = value > 0 ? '+' : '−';
    return '$sign${value.abs().toStringAsFixed(decimals)}';
  }

  static _BannerStyle _styleFor(
    SkyForecastClassification classification, {
    required ColorScheme colors,
    required bool isDark,
  }) {
    return switch (classification) {
      SkyForecastClassification.frontApproaching => _BannerStyle(
          icon: Icons.thunderstorm_outlined,
          accent: isDark ? BgPalette.sky500 : BgPalette.sky700,
          foreground: colors.onSurface,
          background: isDark
              ? BgPalette.slate800
              : BgPalette.sky50,
          border: isDark ? BgPalette.sky700 : BgPalette.sky200,
        ),
      SkyForecastClassification.clearingRidge => _BannerStyle(
          icon: Icons.wb_sunny_outlined,
          accent: isDark ? BgPalette.gold300 : BgPalette.gold600,
          foreground: colors.onSurface,
          background: isDark
              ? BgPalette.slate800
              : BgPalette.gold50,
          border: isDark ? BgPalette.gold600 : BgPalette.gold300,
        ),
      SkyForecastClassification.steady => _BannerStyle(
          icon: Icons.horizontal_rule_rounded,
          accent: colors.onSurfaceVariant,
          foreground: colors.onSurface,
          background: colors.surfaceContainerLow,
          border: colors.outlineVariant,
        ),
    };
  }
}

class _BannerStyle {
  const _BannerStyle({
    required this.icon,
    required this.accent,
    required this.foreground,
    required this.background,
    required this.border,
  });

  final IconData icon;
  final Color accent;
  final Color foreground;
  final Color background;
  final Color border;
}

class _DeltaPill extends StatelessWidget {
  const _DeltaPill({
    required this.label,
    required this.value,
    required this.accent,
  });

  final String label;
  final String value;
  final Color accent;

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
          value,
          style: text.labelMedium?.copyWith(
            color: accent,
            fontFeatures: const <FontFeature>[FontFeature.tabularFigures()],
          ),
        ),
      ],
    );
  }
}

class _ForecastSparklinePainter extends CustomPainter {
  const _ForecastSparklinePainter({
    required this.points,
    required this.strokeColor,
    required this.baselineColor,
  });

  final List<ForecastTrajectoryPoint> points;
  final Color strokeColor;
  final Color baselineColor;

  @override
  void paint(Canvas canvas, Size size) {
    if (points.length < 2) return;

    double minP = points.first.pressureHpa;
    double maxP = points.first.pressureHpa;
    for (final ForecastTrajectoryPoint pt in points) {
      minP = math.min(minP, pt.pressureHpa);
      maxP = math.max(maxP, pt.pressureHpa);
    }
    final double span = math.max(maxP - minP, 1.0);

    final Paint basePaint = Paint()
      ..color = baselineColor
      ..strokeWidth = 1
      ..style = PaintingStyle.stroke;
    canvas.drawLine(
      Offset(0, size.height / 2),
      Offset(size.width, size.height / 2),
      basePaint,
    );

    final Path path = Path();
    for (int i = 0; i < points.length; i++) {
      final double x = (i / (points.length - 1)) * size.width;
      final double norm = (points[i].pressureHpa - minP) / span;
      final double y = size.height - 3 - norm * (size.height - 6);
      if (i == 0) {
        path.moveTo(x, y);
      } else {
        path.lineTo(x, y);
      }
    }

    final Paint linePaint = Paint()
      ..color = strokeColor
      ..strokeWidth = 2
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;
    canvas.drawPath(path, linePaint);
  }

  @override
  bool shouldRepaint(_ForecastSparklinePainter old) =>
      old.points != points ||
      old.strokeColor != strokeColor ||
      old.baselineColor != baselineColor;
}
