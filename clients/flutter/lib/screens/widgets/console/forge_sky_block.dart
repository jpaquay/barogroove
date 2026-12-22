import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../app_theme.dart';
import '../../../providers.dart';
import '../../../widgets/bg_disclosure.dart';
import '../postcard_share_sheet.dart';
import 'barometer_compare_card.dart';
import 'console_mode.dart';
import 'console_tokens.dart';
import 'forge_sky_reading.dart';
import 'sky_forecast_banner.dart';
import 'sky_lab_api.dart';

/// Stable widget keys for [TimedSetlistControls].
class TimedSetlistKeys {
  const TimedSetlistKeys._();

  static const Key panel = Key('forge.timedSetlist.panel');
  static const Key toggle = Key('forge.timedSetlist.toggle');
  static const Key durationSlider = Key('forge.timedSetlist.durationSlider');
  static const Key frontEtaSlider = Key('forge.timedSetlist.frontEtaSlider');
  static const Key peakMarker = Key('forge.timedSetlist.peakMarker');
  static const Key peakSummary = Key('forge.timedSetlist.peakSummary');
}

/// How much of the sky the Forge shows, which is a function of the console
/// mode (`docs/UX_IA_SPEC.md` §5.2, rows "`_SkyStrip`" and "A2UI SkyDial"):
///
/// * **Guided** — the three-value strip. The dial is not built at all.
/// * **Easy**   — the strip, plus `SKY DETAIL` at rung 1, collapsed; the dial is
///   built only once the tile is opened.
/// * **Expert** — the dial replaces the strip and sits at rung 0, expanded.
///
/// The dial itself is the server-described A2UI `sky` surface; this widget only
/// decides whether and where it appears, which is exactly the boundary
/// `A2UI_HANDOFF.md` draws: the backend describes the instrument, the client
/// decides the rung.
class ForgeSkyBlock extends ConsumerWidget {
  const ForgeSkyBlock({
    required this.dial,
    required this.reading,
    this.forecast,
    this.onSimulateCompare,
    super.key,
  });

  final Widget dial;
  final ForgeSkyReading reading;

  /// Optional explicit forecast lookahead (e.g. for tests or pre-fetched
  /// surfaces). When null, falls back to [skyForecastProvider].
  final SkyForecastResult? forecast;

  /// Optional simulator callback forwarded to [BarometerCompareCard] for tests.
  final SkySimulateCallback? onSimulateCompare;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final ConsoleMode mode = ConsoleMode.fromId(
      ref.watch(forgeSelectionProvider).consoleMode,
    );
    final SkyForecastResult? activeForecast =
        forecast ?? ref.watch(skyForecastProvider).valueOrNull;

    final Widget? banner = activeForecast == null
        ? null
        : SkyForecastBanner(
            forecast: activeForecast,
            onSharePostcard: () {
              final ForgeSelection sel = ref.read(forgeSelectionProvider);
              final TimedSetlistConfig timed =
                  ref.read(timedSetlistConfigProvider);
              unawaited(
                showPostcardShareSheet(
                  context,
                  simulationRequest: SkySimulationRequest(
                    themeId: sel.themeId,
                    genreId: sel.genreId,
                    locationLabel: sel.label,
                    durationMin: timed.effectiveDurationMin,
                    frontEtaMin: timed.effectiveFrontEtaMin,
                  ),
                ),
              );
            },
          );

    const Widget timedControls = TimedSetlistControls();
    final Widget compareCard = BarometerCompareCard(
      onSimulate: onSimulateCompare,
    );

    if (mode.showsSkyDialAtGlance) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          KeyedSubtree(key: ForgeKeys.skyDial, child: dial),
          if (banner != null) ...<Widget>[
            const SizedBox(height: BgSpace.md),
            banner,
          ],
          const SizedBox(height: BgSpace.md),
          timedControls,
          const SizedBox(height: BgSpace.md),
          compareCard,
        ],
      );
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        _SkyStrip(reading: reading),
        if (banner != null) ...<Widget>[
          const SizedBox(height: BgSpace.md),
          banner,
        ],
        const SizedBox(height: BgSpace.md),
        timedControls,
        const SizedBox(height: BgSpace.md),
        compareCard,
        if (mode.showsSkyDialBehindDisclosure) ...<Widget>[
          const SizedBox(height: BgSpace.md),
          BgDisclosure(
            key: ForgeKeys.skyDetail,
            label: 'Sky detail',
            // §4: rung-1 tiles default expanded at >= 900, collapsed below.
            initiallyExpanded: BgBreak.disclosureDefaultOpen(context),
            builder: (BuildContext context) =>
                KeyedSubtree(key: ForgeKeys.skyDial, child: dial),
          ),
        ],
      ],
    );
  }
}

/// Surfaces backend `duration_min` (`15..180`) and `front_eta_min` (`0..180`)
/// inputs alongside a live arc peak minute marker.
class TimedSetlistControls extends ConsumerWidget {
  const TimedSetlistControls({super.key});

  static const List<int> _durationPresets = <int>[30, 60, 90, 120];

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final TimedSetlistConfig config = ref.watch(timedSetlistConfigProvider);
    final TimedSetlistNotifier notifier =
        ref.read(timedSetlistConfigProvider.notifier);
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final bool isDark = Theme.of(context).brightness == Brightness.dark;
    final Color peakAccent = isDark ? BgPalette.gold300 : BgPalette.gold600;

    return Semantics(
      container: true,
      label: 'Timed setlist controls',
      value: config.enabled
          ? '${config.clampedDurationMin} minute set peaking at minute '
              '${config.peakMinute}'
          : 'Timed setlist disabled',
      child: Container(
        key: TimedSetlistKeys.panel,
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
              crossAxisAlignment: CrossAxisAlignment.center,
              children: <Widget>[
                Icon(
                  Icons.schedule_rounded,
                  size: BgIcon.inline,
                  color: config.enabled
                      ? colors.primary
                      : colors.onSurfaceVariant,
                ),
                const SizedBox(width: BgSpace.sm),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Text(
                        'Timed Setlist',
                        style: text.titleSmall,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                      Text(
                        config.enabled
                            ? '${config.clampedDurationMin}m window · peak at +${config.peakMinute}m'
                            : 'Match set length (15–180m) to front arrival',
                        style: text.bodySmall?.copyWith(
                          color: colors.onSurfaceVariant,
                          fontFeatures: const <FontFeature>[
                            FontFeature.tabularFigures(),
                          ],
                        ),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: BgSpace.xs),
                Semantics(
                  toggled: config.enabled,
                  label: 'Enable timed setlist alignment',
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(
                      minWidth: 48,
                      minHeight: 48,
                    ),
                    child: Center(
                      child: Switch.adaptive(
                        key: TimedSetlistKeys.toggle,
                        value: config.enabled,
                        onChanged: notifier.setEnabled,
                      ),
                    ),
                  ),
                ),
              ],
            ),
            if (config.enabled) ...<Widget>[
              const SizedBox(height: BgSpace.sm),
              Wrap(
                spacing: BgSpace.xs,
                runSpacing: BgSpace.xs,
                children: <Widget>[
                  for (final int preset in _durationPresets)
                    Semantics(
                      button: true,
                      selected: config.clampedDurationMin == preset,
                      label: 'Set duration to $preset minutes',
                      child: OutlinedButton(
                        onPressed: () => notifier.setDurationMin(preset),
                        style: OutlinedButton.styleFrom(
                          minimumSize: const Size(48, 48),
                          padding: const EdgeInsets.symmetric(
                            horizontal: BgSpace.md,
                          ),
                          backgroundColor: config.clampedDurationMin == preset
                              ? colors.primaryContainer
                              : null,
                        ),
                        child: Text('${preset}m'),
                      ),
                    ),
                ],
              ),
              const SizedBox(height: BgSpace.sm),
              _TimedSliderRow(
                sliderKey: TimedSetlistKeys.durationSlider,
                label: 'Setlist duration',
                valueText: '${config.clampedDurationMin} min',
                semanticsLabel: 'Setlist duration in minutes',
                semanticsValue: '${config.clampedDurationMin} minutes',
                value: config.clampedDurationMin.toDouble(),
                min: TimedSetlistConfig.minDurationMin.toDouble(),
                max: TimedSetlistConfig.maxDurationMin.toDouble(),
                divisions: (TimedSetlistConfig.maxDurationMin -
                        TimedSetlistConfig.minDurationMin) ~/
                    5,
                onChanged: (double v) => notifier.setDurationMin(v.round()),
              ),
              const SizedBox(height: BgSpace.xs),
              _TimedSliderRow(
                sliderKey: TimedSetlistKeys.frontEtaSlider,
                label: 'Front / sunset ETA',
                valueText: '+${config.clampedFrontEtaMin} min',
                semanticsLabel: 'Front arrival ETA in minutes',
                semanticsValue: 'Peak in ${config.clampedFrontEtaMin} minutes',
                value: config.clampedFrontEtaMin.toDouble(),
                min: TimedSetlistConfig.minFrontEtaMin.toDouble(),
                max: TimedSetlistConfig.maxFrontEtaMin.toDouble(),
                divisions: (TimedSetlistConfig.maxFrontEtaMin -
                        TimedSetlistConfig.minFrontEtaMin) ~/
                    5,
                onChanged: (double v) => notifier.setFrontEtaMin(v.round()),
              ),
              const SizedBox(height: BgSpace.sm),
              Semantics(
                label: 'Live arc peak minute marker',
                value: 'Arc peaks at minute ${config.peakMinute} '
                    'of ${config.clampedDurationMin}',
                child: Column(
                  key: TimedSetlistKeys.peakMarker,
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: <Widget>[
                        Flexible(
                          child: Text(
                            'Peak at +${config.peakMinute} min of ${config.clampedDurationMin} min',
                            key: TimedSetlistKeys.peakSummary,
                            style: text.labelMedium?.copyWith(
                              color: peakAccent,
                              fontFeatures: const <FontFeature>[
                                FontFeature.tabularFigures(),
                              ],
                            ),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                        const SizedBox(width: BgSpace.sm),
                        Text(
                          '←/→ adjust',
                          style: text.labelSmall?.copyWith(
                            color: colors.onSurfaceVariant,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: BgSpace.xs),
                    RepaintBoundary(
                      child: SizedBox(
                        height: 40,
                        child: CustomPaint(
                          painter: _TimedArcPeakPainter(
                            peakFraction: config.peakFraction,
                            curveColor: colors.primary,
                            peakColor: peakAccent,
                            gridColor: colors.outlineVariant,
                          ),
                        ),
                      ),
                    ),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: <Widget>[
                        Text(
                          '0m',
                          style: text.labelSmall?.copyWith(
                            color: colors.onSurfaceVariant,
                            fontFeatures: const <FontFeature>[
                              FontFeature.tabularFigures(),
                            ],
                          ),
                        ),
                        Text(
                          'Peak ${config.peakMinute}m',
                          style: text.labelSmall?.copyWith(
                            color: peakAccent,
                            fontFeatures: const <FontFeature>[
                              FontFeature.tabularFigures(),
                            ],
                          ),
                        ),
                        Text(
                          '${config.clampedDurationMin}m',
                          style: text.labelSmall?.copyWith(
                            color: colors.onSurfaceVariant,
                            fontFeatures: const <FontFeature>[
                              FontFeature.tabularFigures(),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _TimedSliderRow extends StatelessWidget {
  const _TimedSliderRow({
    required this.sliderKey,
    required this.label,
    required this.valueText,
    required this.semanticsLabel,
    required this.semanticsValue,
    required this.value,
    required this.min,
    required this.max,
    required this.divisions,
    required this.onChanged,
  });

  final Key sliderKey;
  final String label;
  final String valueText;
  final String semanticsLabel;
  final String semanticsValue;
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
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: <Widget>[
            Expanded(
              child: Text(
                label,
                style: text.labelMedium,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
              ),
            ),
            const SizedBox(width: BgSpace.sm),
            Text(
              valueText,
              style: text.labelMedium?.copyWith(
                color: colors.primary,
                fontFeatures: const <FontFeature>[FontFeature.tabularFigures()],
              ),
            ),
          ],
        ),
        Semantics(
          slider: true,
          label: semanticsLabel,
          value: semanticsValue,
          child: SizedBox(
            height: 48,
            child: Slider(
              key: sliderKey,
              value: value.clamp(min, max),
              min: min,
              max: max,
              divisions: divisions,
              label: valueText,
              onChanged: onChanged,
            ),
          ),
        ),
      ],
    );
  }
}

class _TimedArcPeakPainter extends CustomPainter {
  const _TimedArcPeakPainter({
    required this.peakFraction,
    required this.curveColor,
    required this.peakColor,
    required this.gridColor,
  });

  final double peakFraction;
  final Color curveColor;
  final Color peakColor;
  final Color gridColor;

  @override
  void paint(Canvas canvas, Size size) {
    if (size.width <= 0 || size.height <= 0) return;

    final double clampedPeak = peakFraction.clamp(
      TimedSetlistConfig.peakFractionMin,
      TimedSetlistConfig.peakFractionMax,
    );
    final double baselineY = size.height - 6;
    const double topY = 6;
    final double amplitude = math.max(baselineY - topY, 4);

    final Paint gridPaint = Paint()
      ..color = gridColor
      ..strokeWidth = 1
      ..style = PaintingStyle.stroke;
    canvas.drawLine(
      Offset(0, baselineY),
      Offset(size.width, baselineY),
      gridPaint,
    );

    // Smooth asymmetric bell curve peaking at clampedPeak.
    final Path path = Path();
    const int samples = 36;
    for (int i = 0; i <= samples; i++) {
      final double t = i / samples;
      final double spread = t <= clampedPeak
          ? math.max(clampedPeak, 0.12)
          : math.max(1.0 - clampedPeak, 0.12);
      final double dist = (t - clampedPeak) / spread;
      final double energy = 0.22 + 0.78 * math.exp(-2.2 * dist * dist);
      final double x = t * size.width;
      final double y = baselineY - energy * amplitude;
      if (i == 0) {
        path.moveTo(x, y);
      } else {
        path.lineTo(x, y);
      }
    }

    final Paint curvePaint = Paint()
      ..color = curveColor
      ..strokeWidth = 2
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;
    canvas.drawPath(path, curvePaint);

    // Peak vertical stem and marker dot.
    final double peakX = clampedPeak * size.width;
    final double peakY = baselineY - amplitude;
    final Paint stemPaint = Paint()
      ..color = peakColor.withValues(alpha: 0.6)
      ..strokeWidth = 1.5
      ..style = PaintingStyle.stroke;
    canvas.drawLine(
      Offset(peakX, peakY),
      Offset(peakX, baselineY),
      stemPaint,
    );
    final Paint dotPaint = Paint()
      ..color = peakColor
      ..style = PaintingStyle.fill;
    canvas.drawCircle(Offset(peakX, peakY), 4, dotPaint);
  }

  @override
  bool shouldRepaint(_TimedArcPeakPainter old) =>
      old.peakFraction != peakFraction ||
      old.curveColor != curveColor ||
      old.peakColor != peakColor ||
      old.gridColor != gridColor;
}

/// Three values, one line each on a phone: temperature, pressure + trend,
/// light. Every string is formatted by the backend; a missing surface prints
/// `—` rather than a fabricated number.
class _SkyStrip extends StatelessWidget {
  const _SkyStrip({required this.reading});

  final ForgeSkyReading reading;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;

    final List<Widget> cells = <Widget>[
      _SkyCell(label: 'TEMP VS NORM', value: reading.tempDisplay),
      _SkyCell(
        label: 'PRESSURE 6H',
        value: reading.trendDisplay,
        caption: reading.trendCaption,
      ),
      _SkyCell(label: 'SUN', value: reading.lightDisplay),
    ];

    return Column(
      key: ForgeKeys.skyStrip,
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            for (int i = 0; i < cells.length; i++) ...<Widget>[
              if (i > 0) const SizedBox(width: BgSpace.md),
              Expanded(child: cells[i]),
            ],
          ],
        ),
        if (reading.stale) ...<Widget>[
          const SizedBox(height: BgSpace.xs),
          Text(
            'Last observation is stale.',
            style: text.bodySmall?.copyWith(color: colors.onSurfaceVariant),
          ),
        ],
      ],
    );
  }
}

class _SkyCell extends StatelessWidget {
  const _SkyCell({required this.label, required this.value, this.caption});

  final String label;
  final String? value;
  final String? caption;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Text(
          label,
          style: text.labelSmall?.copyWith(color: colors.onSurfaceVariant),
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
        ),
        Text(
          value ?? '—',
          style: text.titleMedium,
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
        ),
        if (caption != null)
          Text(
            caption!,
            style: text.bodySmall?.copyWith(color: colors.onSurfaceVariant),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
          ),
      ],
    );
  }
}
