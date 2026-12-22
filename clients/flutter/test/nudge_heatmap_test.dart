import 'package:barogroove/api/models.dart';
import 'package:barogroove/app_theme.dart';
import 'package:barogroove/screens/dataviz/dataviz_conversation.dart';
import 'package:barogroove/screens/dataviz/dataviz_qna_transport.dart';
import 'package:barogroove/screens/dataviz_screen.dart';
import 'package:barogroove/screens/widgets/nudge_heatmap.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

List<List<double>> _zeroMatrix() => List<List<double>>.generate(
      9,
      (_) => List<double>.filled(7, 0.0),
    );

NudgeDiffModel _populatedDiff() {
  final List<List<double>> base = _zeroMatrix();
  final List<List<double>> delta = _zeroMatrix();
  final List<List<double>> eff = _zeroMatrix();

  base[0][2] = 0.200;
  delta[0][2] = -0.062;
  eff[0][2] = 0.138;

  base[7][3] = 0.150;
  delta[7][3] = 0.055;
  eff[7][3] = 0.205;

  return NudgeDiffModel.fromJson(<String, Object?>{
    'title': 'Your Sky vs. Base Physics',
    'active': true,
    'matrix_version': 'v1',
    'sky_dims': NudgeDiffModel.defaultSkyDims,
    'sonic_dims': NudgeDiffModel.defaultSonicDims,
    'sample_count': 18,
    'min_samples': 12,
    'samples_until_active': 0,
    'r2': <double>[0.18, 0.22, 0.31, 0.25, 0.20, 0.24, 0.28],
    'mean_r2': 0.24,
    'confidence': 0.60,
    'max_abs_delta': 0.062,
    'base_matrix': base,
    'delta_matrix': delta,
    'effective_matrix': eff,
    'divergences': <Map<String, Object?>>[
      <String, Object?>{
        'sky_dim': 'pressure_trend_6h',
        'sonic_dim': 'tempo',
        'base_value': 0.200,
        'delta': -0.062,
        'effective_value': 0.138,
        'direction': 'dampened',
        'summary':
            'Rising pressure trend leans tempo lower than base physics (-0.062; base +0.200 -> yours +0.138, dampened).',
      },
      <String, Object?>{
        'sky_dim': 'precip_intensity',
        'sonic_dim': 'acousticness',
        'base_value': 0.150,
        'delta': 0.055,
        'effective_value': 0.205,
        'direction': 'amplified',
        'summary':
            'Heavier precipitation leans acousticness higher than base physics (+0.055; base +0.150 -> yours +0.205, amplified).',
      },
    ],
    'summary_lines': <String>[
      'pressure_trend_6h rising pushes tempo down (-0.062)',
    ],
  });
}

NudgeDiffModel _belowThresholdDiff() {
  return NudgeDiffModel.fromJson(<String, Object?>{
    'title': 'Your Sky vs. Base Physics',
    'active': false,
    'matrix_version': 'v1',
    'sky_dims': NudgeDiffModel.defaultSkyDims,
    'sonic_dims': NudgeDiffModel.defaultSonicDims,
    'sample_count': 5,
    'min_samples': 12,
    'samples_until_active': 7,
    'r2': List<double>.filled(7, 0.0),
    'mean_r2': 0.0,
    'confidence': 0.0,
    'max_abs_delta': 0.0,
    'base_matrix': _zeroMatrix(),
    'delta_matrix': _zeroMatrix(),
    'effective_matrix': _zeroMatrix(),
    'divergences': <Object?>[],
    'summary_lines': <String>[],
  });
}

DataVizQnaTransport _noopTransport = (
  String q, {
  required DataVizQnaPhaseSink onPhase,
  String? conversationId,
}) async {
  onPhase(DataVizQnaPhase.drawing);
  return DataVizQnAResponseModel.fromJson(<String, dynamic>{
    'answer_text': 'No-op test answer.',
    'spoken_summary': '',
    'highlight_section': 'pressure_vs_bpm',
    'key_metric_badge': 'Test',
    'model_used': 'gemini-4-neon',
  });
};

void main() {
  group('NudgeHeatmapCard', () {
    testWidgets('shows honest calibrating state below MIN_SAMPLES (12)',
        (WidgetTester tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);

      await tester.pumpWidget(
        MaterialApp(
          theme: BgTheme.light(),
          home: Scaffold(
            body: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: NudgeHeatmapCard(diff: _belowThresholdDiff()),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const ValueKey<String>('nudge-heatmap-empty')),
          findsOneWidget);
      expect(find.byKey(const ValueKey<String>('nudge-heatmap-grid')),
          findsNothing);
      expect(find.text('5 / 12 samples'), findsOneWidget);
      expect(find.text('R² —'), findsOneWidget);
      expect(find.text('Calibrating'), findsOneWidget);
      expect(find.textContaining('7 more forged tracks'), findsOneWidget);
      expect(find.byType(LinearProgressIndicator), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets(
        'renders populated 9x7 heatmap, badges, divergences, and cell inspector at 390x844',
        (WidgetTester tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);

      await tester.pumpWidget(
        MaterialApp(
          theme: BgTheme.light(),
          home: Scaffold(
            body: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: NudgeHeatmapCard(diff: _populatedDiff()),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const ValueKey<String>('nudge-heatmap-grid')),
          findsOneWidget);
      expect(find.byKey(const ValueKey<String>('nudge-heatmap-empty')),
          findsNothing);
      expect(find.text('18 samples'), findsOneWidget);
      expect(find.text('R² 0.24'), findsOneWidget);
      expect(find.text('60% · Moderate'), findsOneWidget);
      expect(find.text('TOP DIVERGENCES'), findsOneWidget);
      expect(find.text('DAMPENED'), findsOneWidget);
      expect(find.text('AMPLIFIED'), findsOneWidget);
      expect(
        find.textContaining('Rising pressure trend leans tempo lower'),
        findsOneWidget,
      );

      // Tap cell (0, 2) -> pressure_trend_6h x tempo
      await tester.tap(find.byKey(const ValueKey<String>('nudge-cell-0-2')));
      await tester.pumpAndSettle();

      expect(find.byKey(const ValueKey<String>('nudge-cell-inspector')),
          findsOneWidget);
      expect(find.text('Pressure Δ6h → tempo'), findsOneWidget);
      expect(find.text('Delta -0.062'), findsOneWidget);
      expect(find.text('Yours +0.138'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets('shows loading skeleton and retryable error state',
        (WidgetTester tester) async {
      bool retried = false;

      await tester.pumpWidget(
        MaterialApp(
          theme: BgTheme.light(),
          home: const Scaffold(
            body: NudgeHeatmapCard(
              diff: NudgeDiffModel.empty,
              isLoading: true,
            ),
          ),
        ),
      );
      expect(find.byKey(const ValueKey<String>('nudge-heatmap-loading')),
          findsOneWidget);

      await tester.pumpWidget(
        MaterialApp(
          theme: BgTheme.light(),
          home: Scaffold(
            body: NudgeHeatmapCard(
              diff: NudgeDiffModel.empty,
              errorMessage: 'Backend offline',
              onRetry: () => retried = true,
            ),
          ),
        ),
      );
      expect(find.byKey(const ValueKey<String>('nudge-heatmap-error')),
          findsOneWidget);
      await tester.tap(find.text('Retry'));
      expect(retried, isTrue);
    });
  });

  group('DataVizScreen empirical pressure_vs_bpm scatter plot', () {
    testWidgets('shows honest empty state when pressure_vs_bpm is empty',
        (WidgetTester tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);

      final DataVizConversation conv =
          DataVizConversation(transport: _noopTransport);
      addTearDown(conv.dispose);

      await tester.pumpWidget(
        ProviderScope(
          child: MaterialApp(
            theme: BgTheme.light(),
            home: DataVizScreen(
              conversation: conv,
              initialDashboard: DataVizDashboardModel.empty,
            ),
          ),
        ),
      );
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 200));

      expect(
        find.byKey(const ValueKey<String>('dataviz-empirical-pressure-strip')),
        findsNothing,
      );
      expect(find.text('No pressure readings on your plays'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets(
        'renders empirical scatter plot and Pressure Sensitivity Index when populated',
        (WidgetTester tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);

      final DataVizConversation conv =
          DataVizConversation(transport: _noopTransport);
      addTearDown(conv.dispose);

      final DataVizDashboardModel populated = DataVizDashboardModel.fromJson(
        <String, dynamic>{
          'summary_stats': <String, dynamic>{
            'total_scrobbles_analyzed': 420,
            'avg_bpm': 104.5,
            'dominant_weather_theme': 'petrichor',
            'pressure_sensitivity_index': 0.78,
          },
          'pressure_vs_bpm': <Map<String, dynamic>>[
            <String, dynamic>{
              'pressure_hpa': 996.4,
              'bpm': 82,
              'energy': 0.42,
              'track_title': 'Roads',
              'artist': 'Portishead',
              'theme_id': 'storm_front',
            },
            <String, dynamic>{
              'pressure_hpa': 1004.2,
              'bpm': 94,
              'energy': 0.55,
              'track_title': 'Teardrop Live',
              'artist': 'Bristol Ensemble',
              'theme_id': 'petrichor',
            },
            <String, dynamic>{
              'pressure_hpa': 1018.5,
              'bpm': 114,
              'energy': 0.72,
              'track_title': 'Golden Drift',
              'artist': 'Air',
              'theme_id': 'golden_hour',
            },
            <String, dynamic>{
              'pressure_hpa': 1026.0,
              'bpm': 126,
              'energy': 0.84,
              'track_title': 'Clear Horizon',
              'artist': 'Phoenix',
              'theme_id': 'heatwave_cruise',
            },
          ],
          'weather_affinity_breakdown': <Map<String, dynamic>>[],
          'hourly_solar_heatmap': <Map<String, dynamic>>[],
          'decade_sonic_dna': <Map<String, dynamic>>[],
        },
      );

      await tester.pumpWidget(
        ProviderScope(
          child: MaterialApp(
            theme: BgTheme.light(),
            home: DataVizScreen(
              conversation: conv,
              initialDashboard: populated,
            ),
          ),
        ),
      );
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 200));

      expect(
        find.byKey(const ValueKey<String>('dataviz-empirical-pressure-strip')),
        findsOneWidget,
      );
      expect(find.text('PSI 78% CORR (|r|=0.78)'), findsOneWidget);
      expect(find.text('4 correlated plays'), findsOneWidget);
      expect(find.text('No pressure readings on your plays'), findsNothing);
      expect(find.text('Portishead — Roads'), findsOneWidget);
      expect(find.text('996.4 hPa'), findsOneWidget);
      expect(find.text('82 BPM'), findsOneWidget);

      // Select another point chip (scroll horizontal ListView if off-screen)
      // and confirm inspector updates.
      final Finder chipFinder = find.text('1026 hPa (126 BPM)');
      if (chipFinder.evaluate().isEmpty) {
        final Finder horizScroll = find.byWidgetPredicate(
          (Widget w) => w is Scrollable && w.axisDirection == AxisDirection.right,
        );
        final Finder chipStrip = horizScroll.last;
        await tester.ensureVisible(chipStrip);
        await tester.pumpAndSettle();
        await tester.scrollUntilVisible(
          chipFinder,
          120,
          scrollable: chipStrip,
        );
      }
      await tester.ensureVisible(chipFinder);
      await tester.pumpAndSettle();
      await tester.tap(chipFinder);
      await tester.pumpAndSettle();
      expect(find.text('Phoenix — Clear Horizon'), findsOneWidget);
      expect(find.text('126 BPM'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  });
}
