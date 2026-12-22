/// "Your Sky vs. Base Physics" 9×7 personalization heatmap widget.
///
/// Renders the per-user ridge-regression matrix diff returned by
/// `GET /api/almanac/nudge-diff`:
///   * Honest empty / calibrating state below `MIN_SAMPLES` (12) — never
///     fabricates coefficients or R² scores.
///   * Diverging 9×7 heatmap wrapped in a [RepaintBoundary] and [Semantics]
///     when active, with tap-to-inspect cell details.
///   * Sample count, mean R², confidence badge, and top human-readable
///     divergences.
library;

import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../api/models.dart';
import '../../app_theme.dart';

const String _kNoMetric = '—';

const Map<String, String> _kSkyShortLabels = <String, String>{
  'pressure_trend_6h': 'Pressure Δ6h',
  'pressure_norm_deviation': 'Pressure Dev',
  'temp_norm_deviation': 'Temp Dev',
  'sun_elevation': 'Sun Elev',
  'golden_hour_proximity': 'Golden Hour',
  'gust_variance': 'Gust Var',
  'cloud_depth': 'Cloud Depth',
  'precip_intensity': 'Precip',
  'daylight_delta': 'Daylight Δ',
};

const Map<String, String> _kSonicShortLabels = <String, String>{
  'valence': 'Val',
  'energy': 'Eng',
  'tempo': 'Tmp',
  'acousticness': 'Aco',
  'density': 'Den',
  'grit': 'Grt',
  'spatiality': 'Spa',
};

class NudgeHeatmapCard extends StatefulWidget {
  const NudgeHeatmapCard({
    super.key,
    required this.diff,
    this.isLoading = false,
    this.errorMessage,
    this.onRetry,
  });

  final NudgeDiffModel diff;
  final bool isLoading;
  final String? errorMessage;
  final VoidCallback? onRetry;

  @override
  State<NudgeHeatmapCard> createState() => _NudgeHeatmapCardState();
}

class _NudgeHeatmapCardState extends State<NudgeHeatmapCard> {
  int? _selectedRow;
  int? _selectedCol;

  NudgeDiffModel get _diff => widget.diff;

  String _skyLabel(String dim) =>
      _kSkyShortLabels[dim] ?? dim.replaceAll('_', ' ');

  String _sonicShort(String dim) =>
      _kSonicShortLabels[dim] ??
      (dim.length > 3 ? dim.substring(0, 3) : dim);

  String _signed(double value) =>
      '${value >= 0 ? '+' : ''}${value.toStringAsFixed(3)}';

  double _matrixValue(List<List<double>> matrix, int r, int c) {
    if (r < 0 || r >= matrix.length) return 0.0;
    final List<double> row = matrix[r];
    if (c < 0 || c >= row.length) return 0.0;
    return row[c];
  }

  Color _cellColor(double delta, double scaleMax, ColorScheme colors) {
    final double mag = scaleMax > 0
        ? (delta.abs() / scaleMax).clamp(0.0, 1.0)
        : 0.0;
    if (mag < 0.04) {
      return colors.surfaceContainerHighest.withValues(alpha: 0.55);
    }
    final double alpha = 0.18 + (mag * 0.67);
    if (delta > 0) {
      return BgPalette.gold500.withValues(alpha: alpha);
    }
    return BgPalette.sky600.withValues(alpha: alpha);
  }

  Color _cellTextColor(double delta, double scaleMax, ColorScheme colors) {
    final double mag = scaleMax > 0
        ? (delta.abs() / scaleMax).clamp(0.0, 1.0)
        : 0.0;
    if (mag >= 0.55) {
      return BgPalette.white;
    }
    return colors.onSurface;
  }

  @override
  Widget build(BuildContext context) {
    final ThemeData theme = Theme.of(context);
    final ColorScheme colors = theme.colorScheme;
    final TextTheme text = theme.textTheme;
    final BgColors bg = theme.bg;

    return Semantics(
      container: true,
      label: '${_diff.title} personalization heatmap',
      child: Container(
        key: const ValueKey<String>('nudge-heatmap-card'),
        padding: const EdgeInsets.all(BgSpace.lg),
        decoration: BoxDecoration(
          color: colors.surface,
          borderRadius: BgSpace.br,
          border: Border.all(color: bg.hairline),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            _buildHeader(context, colors, text, bg),
            const SizedBox(height: BgSpace.md),
            if (widget.isLoading)
              _buildSkeleton(colors)
            else if (widget.errorMessage != null)
              _buildErrorState(context, colors, text)
            else if (!_diff.hasSufficientSamples)
              _buildBelowThresholdState(context, colors, text, bg)
            else
              _buildPopulatedHeatmap(context, colors, text, bg),
          ],
        ),
      ),
    );
  }

  Widget _buildHeader(
    BuildContext context,
    ColorScheme colors,
    TextTheme text,
    BgColors bg,
  ) {
    final bool active = _diff.hasSufficientSamples;
    final String sampleBadge = active
        ? '${_diff.sampleCount} samples'
        : '${_diff.sampleCount} / ${_diff.minSamples} samples';
    final String r2Badge =
        active ? 'R² ${_diff.meanR2.toStringAsFixed(2)}' : 'R² $_kNoMetric';
    final String confidenceText = active
        ? '${(_diff.confidence * 100).round()}% · ${_diff.confidenceTier}'
        : _diff.confidenceTier;

    final Color confidenceColor = active
        ? (_diff.confidence >= 0.70 ? bg.statusOk : bg.accent)
        : colors.onSurfaceVariant;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Icon(Icons.grid_on_rounded, size: BgIcon.inline, color: bg.accent),
            const SizedBox(width: BgSpace.sm),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(
                    _diff.title,
                    style: text.titleSmall?.copyWith(
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    '9×7 sky-to-sonic ridge-regression delta against base physics',
                    style: text.bodySmall?.copyWith(
                      color: colors.onSurfaceVariant,
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
        const SizedBox(height: BgSpace.sm),
        Wrap(
          spacing: BgSpace.sm,
          runSpacing: BgSpace.xs,
          children: <Widget>[
            _MetricBadge(
              key: const ValueKey<String>('nudge-sample-badge'),
              label: sampleBadge,
              tone: colors.onSurface,
              background: bg.surfaceSunken,
              borderColor: bg.hairline,
            ),
            _MetricBadge(
              key: const ValueKey<String>('nudge-r2-badge'),
              label: r2Badge,
              tone: colors.onSurface,
              background: bg.surfaceSunken,
              borderColor: bg.hairline,
            ),
            _MetricBadge(
              key: const ValueKey<String>('nudge-confidence-badge'),
              label: confidenceText,
              tone: confidenceColor,
              background: confidenceColor.withValues(alpha: 0.10),
              borderColor: confidenceColor.withValues(alpha: 0.35),
            ),
          ],
        ),
      ],
    );
  }

  Widget _buildSkeleton(ColorScheme colors) {
    return Container(
      key: const ValueKey<String>('nudge-heatmap-loading'),
      height: 180,
      width: double.infinity,
      decoration: BoxDecoration(
        color: colors.surfaceContainerHighest.withValues(alpha: 0.45),
        borderRadius: BgSpace.brSm,
      ),
    );
  }

  Widget _buildErrorState(
    BuildContext context,
    ColorScheme colors,
    TextTheme text,
  ) {
    return Container(
      key: const ValueKey<String>('nudge-heatmap-error'),
      padding: const EdgeInsets.all(BgSpace.md),
      decoration: BoxDecoration(
        borderRadius: BgSpace.brSm,
        border: Border.all(color: BgPalette.warn.withValues(alpha: 0.45)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          const Icon(Icons.info_outline, size: 16, color: BgPalette.warn),
          const SizedBox(width: BgSpace.sm),
          Expanded(
            child: Text(
              widget.errorMessage ?? 'Could not load personalization diff.',
              style: text.bodySmall?.copyWith(color: colors.onSurfaceVariant),
            ),
          ),
          if (widget.onRetry != null) ...<Widget>[
            const SizedBox(width: BgSpace.sm),
            TextButton(
              onPressed: widget.onRetry,
              child: const Text('Retry'),
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildBelowThresholdState(
    BuildContext context,
    ColorScheme colors,
    TextTheme text,
    BgColors bg,
  ) {
    final int remaining = _diff.remainingSamples;
    final String plural = remaining == 1 ? '' : 's';

    return Semantics(
      container: true,
      label:
          'Personalization calibrating: ${_diff.sampleCount} of ${_diff.minSamples} feedback signals recorded',
      child: Container(
        key: const ValueKey<String>('nudge-heatmap-empty'),
        padding: const EdgeInsets.all(BgSpace.md),
        decoration: BoxDecoration(
          color: bg.surfaceSunken,
          borderRadius: BgSpace.brSm,
          border: Border.all(color: bg.hairline),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Icon(
                  Icons.tune_outlined,
                  size: BgIcon.inline,
                  color: colors.onSurfaceVariant,
                ),
                const SizedBox(width: BgSpace.sm),
                Expanded(
                  child: Text(
                    'Calibrating your personal physics',
                    style: text.bodyMedium?.copyWith(
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: BgSpace.xs),
            Text(
              'Love or skip $remaining more forged track$plural to reach '
              '${_diff.minSamples} signals and activate your personal 9×7 '
              'sky-to-sonic matrix. Until then, sets use base physics without '
              'guessing.',
              style: text.bodySmall?.copyWith(color: colors.onSurfaceVariant),
            ),
            const SizedBox(height: BgSpace.md),
            ClipRRect(
              borderRadius: BorderRadius.circular(4),
              child: LinearProgressIndicator(
                value: _diff.progressFraction,
                minHeight: 6,
                backgroundColor: colors.outlineVariant.withValues(alpha: 0.4),
                color: bg.accent,
              ),
            ),
            const SizedBox(height: BgSpace.xs),
            Text(
              '${_diff.sampleCount} of ${_diff.minSamples} feedback signals logged',
              style: text.labelSmall?.copyWith(color: colors.onSurfaceVariant),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildPopulatedHeatmap(
    BuildContext context,
    ColorScheme colors,
    TextTheme text,
    BgColors bg,
  ) {
    final List<String> skyDims = _diff.skyDims;
    final List<String> sonicDims = _diff.sonicDims;
    final double scaleMax = math.max(_diff.maxAbsDelta, 0.08);

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        // Diverging 9×7 matrix wrapped in RepaintBoundary + horizontal scroll
        // so narrow mobile viewports (390×844) never overflow.
        RepaintBoundary(
          child: Semantics(
            container: true,
            label:
                '9 by 7 transfer matrix heatmap comparing your personal nudge to base physics',
            child: SingleChildScrollView(
              key: const ValueKey<String>('nudge-heatmap-grid'),
              scrollDirection: Axis.horizontal,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  // Column headers (7 sonic dims)
                  Row(
                    children: <Widget>[
                      const SizedBox(width: 96),
                      for (final String sonic in sonicDims)
                        SizedBox(
                          width: 38,
                          child: Tooltip(
                            message: sonic,
                            child: Text(
                              _sonicShort(sonic),
                              textAlign: TextAlign.center,
                              style: text.labelSmall?.copyWith(
                                fontWeight: FontWeight.w700,
                                color: colors.onSurfaceVariant,
                              ),
                            ),
                          ),
                        ),
                    ],
                  ),
                  const SizedBox(height: BgSpace.xs),
                  // 9 sky rows
                  for (int r = 0; r < skyDims.length; r++)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 3),
                      child: Row(
                        children: <Widget>[
                          SizedBox(
                            width: 96,
                            child: Text(
                              _skyLabel(skyDims[r]),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: text.labelSmall?.copyWith(
                                color: colors.onSurfaceVariant,
                              ),
                            ),
                          ),
                          for (int c = 0; c < sonicDims.length; c++)
                            _buildCell(
                              row: r,
                              col: c,
                              skyDim: skyDims[r],
                              sonicDim: sonicDims[c],
                              delta: _matrixValue(_diff.deltaMatrix, r, c),
                              scaleMax: scaleMax,
                              colors: colors,
                            ),
                        ],
                      ),
                    ),
                ],
              ),
            ),
          ),
        ),
        const SizedBox(height: BgSpace.sm),

        // Legend strip
        Wrap(
          spacing: BgSpace.md,
          runSpacing: BgSpace.xs,
          children: <Widget>[
            _LegendSwatch(
              color: BgPalette.sky600.withValues(alpha: 0.7),
              label: 'Lower than base',
            ),
            _LegendSwatch(
              color: colors.surfaceContainerHighest.withValues(alpha: 0.7),
              label: 'Base physics',
            ),
            _LegendSwatch(
              color: BgPalette.gold500.withValues(alpha: 0.7),
              label: 'Higher than base',
            ),
          ],
        ),

        // Selected cell inspector
        if (_selectedRow != null &&
            _selectedCol != null &&
            _selectedRow! < skyDims.length &&
            _selectedCol! < sonicDims.length) ...<Widget>[
          const SizedBox(height: BgSpace.md),
          _buildSelectedInspector(
            context,
            row: _selectedRow!,
            col: _selectedCol!,
            skyDim: skyDims[_selectedRow!],
            sonicDim: sonicDims[_selectedCol!],
            bg: bg,
            text: text,
            colors: colors,
          ),
        ],

        // Top human-readable divergences
        if (_diff.divergences.isNotEmpty ||
            _diff.summaryLines.isNotEmpty) ...<Widget>[
          const SizedBox(height: BgSpace.md),
          Divider(height: 1, color: bg.hairline),
          const SizedBox(height: BgSpace.md),
          Text(
            'TOP DIVERGENCES',
            style: text.labelSmall?.copyWith(
              fontWeight: FontWeight.w800,
              letterSpacing: 0.6,
              color: colors.onSurfaceVariant,
            ),
          ),
          const SizedBox(height: BgSpace.sm),
          if (_diff.divergences.isNotEmpty)
            for (final NudgeDivergenceModel div in _diff.divergences.take(5))
              _buildDivergenceRow(div, colors, text, bg)
          else
            for (final String line in _diff.summaryLines.take(5))
              Padding(
                padding: const EdgeInsets.only(bottom: BgSpace.xs),
                child: Text(
                  '· $line',
                  style: text.bodySmall?.copyWith(color: colors.onSurface),
                ),
              ),
        ],
      ],
    );
  }

  Widget _buildCell({
    required int row,
    required int col,
    required String skyDim,
    required String sonicDim,
    required double delta,
    required double scaleMax,
    required ColorScheme colors,
  }) {
    final bool selected = _selectedRow == row && _selectedCol == col;
    final Color fill = _cellColor(delta, scaleMax, colors);
    final Color fg = _cellTextColor(delta, scaleMax, colors);
    final String shortVal = delta.abs() < 0.005
        ? '·'
        : '${delta > 0 ? '+' : ''}${delta.toStringAsFixed(2)}';

    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 1.5),
      child: Semantics(
        button: true,
        selected: selected,
        label: '$skyDim to $sonicDim delta ${_signed(delta)}',
        child: Tooltip(
          message: '${_skyLabel(skyDim)} → $sonicDim: ${_signed(delta)}',
          child: InkWell(
            key: ValueKey<String>('nudge-cell-$row-$col'),
            borderRadius: BorderRadius.circular(4),
            onTap: () {
              setState(() {
                _selectedRow = row;
                _selectedCol = col;
              });
            },
            child: Container(
              width: 35,
              height: 24,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                color: fill,
                borderRadius: BorderRadius.circular(4),
                border: Border.all(
                  color: selected
                      ? colors.onSurface
                      : colors.outlineVariant.withValues(alpha: 0.35),
                  width: selected ? 1.5 : 0.75,
                ),
              ),
              child: Text(
                shortVal,
                style: TextStyle(
                  fontSize: 9,
                  fontWeight: FontWeight.w700,
                  color: fg,
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildSelectedInspector(
    BuildContext context, {
    required int row,
    required int col,
    required String skyDim,
    required String sonicDim,
    required BgColors bg,
    required TextTheme text,
    required ColorScheme colors,
  }) {
    final double baseVal = _matrixValue(_diff.baseMatrix, row, col);
    final double deltaVal = _matrixValue(_diff.deltaMatrix, row, col);
    final double effVal = _matrixValue(_diff.effectiveMatrix, row, col);

    return Container(
      key: const ValueKey<String>('nudge-cell-inspector'),
      padding: const EdgeInsets.all(BgSpace.sm),
      decoration: BoxDecoration(
        color: bg.surfaceSunken,
        borderRadius: BgSpace.brSm,
        border: Border.all(color: bg.hairline),
      ),
      child: Wrap(
        spacing: BgSpace.md,
        runSpacing: BgSpace.xs,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: <Widget>[
          Text(
            '${_skyLabel(skyDim)} → $sonicDim',
            style: text.labelMedium?.copyWith(fontWeight: FontWeight.w700),
          ),
          Text(
            'Base ${_signed(baseVal)}',
            style: text.labelSmall?.copyWith(color: colors.onSurfaceVariant),
          ),
          Text(
            'Delta ${_signed(deltaVal)}',
            style: text.labelSmall?.copyWith(
              fontWeight: FontWeight.w700,
              color: deltaVal >= 0 ? BgPalette.gold600 : BgPalette.sky700,
            ),
          ),
          Text(
            'Yours ${_signed(effVal)}',
            style: text.labelSmall?.copyWith(fontWeight: FontWeight.w700),
          ),
        ],
      ),
    );
  }

  Widget _buildDivergenceRow(
    NudgeDivergenceModel div,
    ColorScheme colors,
    TextTheme text,
    BgColors bg,
  ) {
    final Color dirColor = switch (div.direction) {
      'reversed' => BgPalette.danger,
      'amplified' => BgPalette.gold600,
      'dampened' => BgPalette.sky700,
      _ => bg.accent,
    };

    return Padding(
      padding: const EdgeInsets.only(bottom: BgSpace.sm),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
            decoration: BoxDecoration(
              color: dirColor.withValues(alpha: 0.12),
              borderRadius: BorderRadius.circular(4),
              border: Border.all(color: dirColor.withValues(alpha: 0.35)),
            ),
            child: Text(
              div.direction.toUpperCase(),
              style: TextStyle(
                fontSize: 9,
                fontWeight: FontWeight.w800,
                color: dirColor,
              ),
            ),
          ),
          const SizedBox(width: BgSpace.sm),
          Expanded(
            child: Text(
              div.summary,
              style: text.bodySmall?.copyWith(color: colors.onSurface),
            ),
          ),
        ],
      ),
    );
  }
}

class _MetricBadge extends StatelessWidget {
  const _MetricBadge({
    super.key,
    required this.label,
    required this.tone,
    required this.background,
    required this.borderColor,
  });

  final String label;
  final Color tone;
  final Color background;
  final Color borderColor;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: BgSpace.sm, vertical: 3),
      decoration: BoxDecoration(
        color: background,
        borderRadius: BorderRadius.circular(BgSpace.radiusSm),
        border: Border.all(color: borderColor),
      ),
      child: Text(
        label,
        style: TextStyle(
          fontSize: 11,
          fontWeight: FontWeight.w700,
          color: tone,
        ),
      ),
    );
  }
}

class _LegendSwatch extends StatelessWidget {
  const _LegendSwatch({required this.color, required this.label});

  final Color color;
  final String label;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Container(
          width: 10,
          height: 10,
          decoration: BoxDecoration(
            color: color,
            borderRadius: BorderRadius.circular(2),
          ),
        ),
        const SizedBox(width: 4),
        Text(
          label,
          style: TextStyle(
            fontSize: 10,
            color: colors.onSurfaceVariant,
          ),
        ),
      ],
    );
  }
}
