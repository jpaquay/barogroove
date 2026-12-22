/// Compact 1-tap "Flip the Barometer" onboarding card.
///
/// Compares a falling pressure front (`front_collapse`, `-9.0 hPa/6h`) against
/// a rising clearing ridge (`ridge_building`, `+7.5 hPa/6h`) by calling
/// `POST /api/sky/simulate`. When offline or unreachable, degrades honestly
/// with zero fabricated metrics.
library;

import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../api/client.dart';
import '../../../app_theme.dart';
import '../../../providers.dart';
import 'sky_lab_api.dart';

/// Callback signature matching `SkyLabApi.simulate` for dependency injection in
/// widget tests.
typedef SkySimulateCallback = Future<ApiResult<SkySimulationResult>> Function(
  SkySimulationRequest request,
);

/// Stable widget keys for [BarometerCompareCard].
class BarometerCompareKeys {
  const BarometerCompareKeys._();

  static const Key card = Key('forge.barometerCompare.card');
  static const Key compareButton = Key('forge.barometerCompare.button');
  static const Key fallingColumn = Key('forge.barometerCompare.falling');
  static const Key risingColumn = Key('forge.barometerCompare.rising');
  static const Key offlineNotice = Key('forge.barometerCompare.offline');
  static const Key retryButton = Key('forge.barometerCompare.retry');
  static const Key applyFallingButton =
      Key('forge.barometerCompare.applyFalling');
  static const Key applyRisingButton =
      Key('forge.barometerCompare.applyRising');
}

class BarometerCompareCard extends ConsumerStatefulWidget {
  const BarometerCompareCard({
    this.onSimulate,
    this.onApplyScenario,
    super.key,
  });

  /// Optional simulator override for tests. Defaults to
  /// `ref.read(skyLabApiProvider).simulate`.
  final SkySimulateCallback? onSimulate;

  /// Optional callback when the user applies either compared scenario.
  /// Defaults to updating `forgeSelectionProvider.notifier.setScenario`.
  final ValueChanged<String>? onApplyScenario;

  @override
  ConsumerState<BarometerCompareCard> createState() =>
      _BarometerCompareCardState();
}

class _BarometerCompareCardState extends ConsumerState<BarometerCompareCard> {
  static const double _fallingHpa = -9.0;
  static const double _risingHpa = 7.5;

  bool _loading = false;
  SkySimulationResult? _falling;
  SkySimulationResult? _rising;
  String? _offlineError;

  Future<void> _runCompare() async {
    if (_loading) return;
    setState(() {
      _loading = true;
      _offlineError = null;
    });

    final ForgeSelection selection = ref.read(forgeSelectionProvider);
    final TimedSetlistConfig timed = ref.read(timedSetlistConfigProvider);
    final SkySimulateCallback simulate =
        widget.onSimulate ?? ref.read(skyLabApiProvider).simulate;

    final SkySimulationRequest fallingReq = SkySimulationRequest(
      pressureTrend6h: SkySimulationRequest.hpaToNormalizedTrend(_fallingHpa),
      goldenHourProximity: 0.4,
      gustVariance: 0.65,
      scenario: 'front_collapse',
      themeId: selection.themeId,
      genreId: selection.genreId,
      locationLabel: selection.label,
      durationMin: timed.effectiveDurationMin,
      frontEtaMin: timed.effectiveFrontEtaMin,
    );

    final SkySimulationRequest risingReq = SkySimulationRequest(
      pressureTrend6h: SkySimulationRequest.hpaToNormalizedTrend(_risingHpa),
      goldenHourProximity: 0.4,
      gustVariance: 0.2,
      scenario: 'ridge_building',
      themeId: selection.themeId,
      genreId: selection.genreId,
      locationLabel: selection.label,
      durationMin: timed.effectiveDurationMin,
      frontEtaMin: timed.effectiveFrontEtaMin,
    );

    final List<ApiResult<SkySimulationResult>> results =
        await Future.wait<ApiResult<SkySimulationResult>>(
      <Future<ApiResult<SkySimulationResult>>>[
        simulate(fallingReq),
        simulate(risingReq),
      ],
    );

    if (!mounted) return;

    final SkySimulationResult? fallingRes = results[0].valueOrNull;
    final SkySimulationResult? risingRes = results[1].valueOrNull;

    if (fallingRes == null || risingRes == null) {
      final String reason = results[0].failureOrNull?.message ??
          results[1].failureOrNull?.message ??
          'Simulator unreachable.';
      setState(() {
        _loading = false;
        _falling = null;
        _rising = null;
        _offlineError = reason;
      });
      return;
    }

    setState(() {
      _loading = false;
      _falling = fallingRes;
      _rising = risingRes;
      _offlineError = null;
    });
  }

  void _applyScenario(String scenarioId) {
    if (widget.onApplyScenario != null) {
      widget.onApplyScenario!(scenarioId);
      return;
    }
    ref.read(forgeSelectionProvider.notifier).setScenario(scenarioId);
  }

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final bool isDark = Theme.of(context).brightness == Brightness.dark;
    final bool hasComparison = _falling != null && _rising != null;

    return Semantics(
      container: true,
      label: 'Flip the Barometer pressure comparison card',
      child: Container(
        key: BarometerCompareKeys.card,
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
                  Icons.compare_arrows_rounded,
                  size: BgIcon.inline,
                  color: colors.primary,
                ),
                const SizedBox(width: BgSpace.sm),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Text(
                        'Flip the Barometer',
                        style: text.titleSmall,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                      Text(
                        'Compare falling vs rising pressure on your set',
                        style: text.bodySmall?.copyWith(
                          color: colors.onSurfaceVariant,
                        ),
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: BgSpace.sm),
                Semantics(
                  button: true,
                  label: 'Flip the barometer to compare falling and rising pressure',
                  child: FilledButton.tonal(
                    key: BarometerCompareKeys.compareButton,
                    onPressed: _loading ? null : () => unawaited(_runCompare()),
                    style: FilledButton.styleFrom(
                      minimumSize: const Size(48, 48),
                      padding: const EdgeInsets.symmetric(
                        horizontal: BgSpace.md,
                      ),
                    ),
                    child: Text(hasComparison ? 'Refresh' : 'Compare'),
                  ),
                ),
              ],
            ),
            if (_loading) ...<Widget>[
              const SizedBox(height: BgSpace.sm),
              const LinearProgressIndicator(minHeight: 3),
            ],
            if (_offlineError != null) ...<Widget>[
              const SizedBox(height: BgSpace.sm),
              _OfflineNotice(
                message: _offlineError!,
                onRetry: _loading ? null : () => unawaited(_runCompare()),
              ),
            ],
            if (hasComparison) ...<Widget>[
              const SizedBox(height: BgSpace.md),
              _ComparisonGrid(
                falling: _falling!,
                rising: _rising!,
                isDark: isDark,
                onApplyFalling: () => _applyScenario('front_collapse'),
                onApplyRising: () => _applyScenario('ridge_building'),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _OfflineNotice extends StatelessWidget {
  const _OfflineNotice({
    required this.message,
    required this.onRetry,
  });

  final String message;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;

    return Semantics(
      liveRegion: true,
      label: 'Barometer simulator offline: $message',
      child: Container(
        key: BarometerCompareKeys.offlineNotice,
        padding: const EdgeInsets.all(BgSpace.sm),
        decoration: BoxDecoration(
          color: colors.surface,
          borderRadius: BgSpace.brSm,
          border: Border.all(color: colors.outlineVariant),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: <Widget>[
            Icon(
              Icons.cloud_off_outlined,
              size: BgIcon.inline,
              color: colors.onSurfaceVariant,
            ),
            const SizedBox(width: BgSpace.sm),
            Expanded(
              child: Text(
                'Simulator unavailable offline — no live metrics to compare. ($message)',
                style: text.bodySmall?.copyWith(
                  color: colors.onSurfaceVariant,
                ),
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
              ),
            ),
            const SizedBox(width: BgSpace.xs),
            Semantics(
              button: true,
              label: 'Retry barometer comparison',
              child: TextButton(
                key: BarometerCompareKeys.retryButton,
                onPressed: onRetry,
                style: TextButton.styleFrom(
                  minimumSize: const Size(48, 48),
                ),
                child: const Text('Retry'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _ComparisonGrid extends StatelessWidget {
  const _ComparisonGrid({
    required this.falling,
    required this.rising,
    required this.isDark,
    required this.onApplyFalling,
    required this.onApplyRising,
  });

  final SkySimulationResult falling;
  final SkySimulationResult rising;
  final bool isDark;
  final VoidCallback onApplyFalling;
  final VoidCallback onApplyRising;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final double bpmDelta = rising.bpm - falling.bpm;
    final String sign = bpmDelta > 0.05
        ? '+'
        : bpmDelta < -0.05
            ? '−'
            : '';
    final String deltaLabel =
        'Barometer shift: $sign${bpmDelta.abs().toStringAsFixed(1)} BPM (falling → rising)';

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Expanded(
              child: _ScenarioPane(
                paneKey: BarometerCompareKeys.fallingColumn,
                applyKey: BarometerCompareKeys.applyFallingButton,
                title: 'Falling',
                trendLabel: '−9.0 hPa/6h',
                accent: isDark ? BgPalette.sky500 : BgPalette.sky700,
                result: falling,
                applyLabel: 'Use falling',
                onApply: onApplyFalling,
              ),
            ),
            const SizedBox(width: BgSpace.sm),
            Expanded(
              child: _ScenarioPane(
                paneKey: BarometerCompareKeys.risingColumn,
                applyKey: BarometerCompareKeys.applyRisingButton,
                title: 'Rising',
                trendLabel: '+7.5 hPa/6h',
                accent: isDark ? BgPalette.gold300 : BgPalette.gold600,
                result: rising,
                applyLabel: 'Use rising',
                onApply: onApplyRising,
              ),
            ),
          ],
        ),
        const SizedBox(height: BgSpace.sm),
        Text(
          deltaLabel,
          style: text.labelMedium?.copyWith(
            color: colors.onSurfaceVariant,
            fontFeatures: const <FontFeature>[FontFeature.tabularFigures()],
          ),
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
        ),
      ],
    );
  }
}

class _ScenarioPane extends StatelessWidget {
  const _ScenarioPane({
    required this.paneKey,
    required this.applyKey,
    required this.title,
    required this.trendLabel,
    required this.accent,
    required this.result,
    required this.applyLabel,
    required this.onApply,
  });

  final Key paneKey;
  final Key applyKey;
  final String title;
  final String trendLabel;
  final Color accent;
  final SkySimulationResult result;
  final String applyLabel;
  final VoidCallback onApply;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final double? valence = result.sonic['valence'];

    return Semantics(
      container: true,
      label: '$title pressure scenario ($trendLabel): '
          '${result.bpm.toStringAsFixed(1)} BPM, '
          '${result.arc.name} arc, ${result.suggestedTheme.name} theme',
      child: Container(
        key: paneKey,
        padding: const EdgeInsets.all(BgSpace.sm),
        decoration: BoxDecoration(
          color: colors.surface,
          borderRadius: BgSpace.brSm,
          border: Border.all(color: colors.outlineVariant),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Text(
              '$title · $trendLabel',
              style: text.labelSmall?.copyWith(color: accent),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
            const SizedBox(height: BgSpace.xxs),
            Text(
              '${result.bpm.toStringAsFixed(1)} BPM',
              style: text.titleMedium?.copyWith(
                fontFeatures: const <FontFeature>[FontFeature.tabularFigures()],
              ),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
            Text(
              'Arc: ${result.arc.name}',
              style: text.bodySmall?.copyWith(color: colors.onSurfaceVariant),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
            Text(
              'Theme: ${result.suggestedTheme.name}',
              style: text.bodySmall?.copyWith(color: colors.onSurfaceVariant),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
            if (valence != null)
              Text(
                'Valence: ${(valence * 100).round()}%',
                style: text.bodySmall?.copyWith(
                  color: colors.onSurfaceVariant,
                  fontFeatures: const <FontFeature>[
                    FontFeature.tabularFigures(),
                  ],
                ),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
              ),
            const SizedBox(height: BgSpace.xs),
            Semantics(
              button: true,
              label: '$applyLabel scenario',
              child: OutlinedButton(
                key: applyKey,
                onPressed: onApply,
                style: OutlinedButton.styleFrom(
                  minimumSize: const Size(48, 48),
                  padding: const EdgeInsets.symmetric(horizontal: BgSpace.sm),
                ),
                child: Text(
                  applyLabel,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
