/// Unit and widget tests for the Interactive Atmospheric Lab UI:
///   * What-If Sky Lab slider/drag scrubbing + <= 120ms debounce
///   * Live preview rendering (BPM, ArcShape, suggested theme, SonicVector, attribution)
///   * "Storm Approaching" forecast banner states (front_approaching, clearing_ridge, steady)
///   * ForgeSkyBlock integration + RepaintBoundary & >= 48x48dp touch targets
library;

import 'dart:convert';

import 'package:barogroove/a2ui/catalog.dart';
import 'package:barogroove/a2ui/components/sky_dial.dart';
import 'package:barogroove/a2ui/messages.dart';
import 'package:barogroove/a2ui/renderer.dart';
import 'package:barogroove/api/client.dart';
import 'package:barogroove/api/models.dart';
import 'package:barogroove/app_theme.dart';
import 'package:barogroove/providers.dart';
import 'package:barogroove/screens/widgets/console/console_tokens.dart';
import 'package:barogroove/screens/widgets/console/forge_sky_block.dart';
import 'package:barogroove/screens/widgets/console/forge_sky_reading.dart';
import 'package:barogroove/screens/widgets/console/sky_forecast_banner.dart';
import 'package:barogroove/screens/widgets/console/sky_lab_api.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

SkySimulationResult _sampleSimulation({
  double bpm = 114.5,
  String arcName = 'Slow Build',
  String themeName = 'Storm Front',
}) {
  return SkySimulationResult(
    sky: const <String, double>{
      'pressure_trend_6h': -0.5,
      'golden_hour_proximity': 0.7,
      'gust_variance': 0.45,
    },
    sonic: const <String, double>{
      'energy': 0.68,
      'valence': 0.34,
      'danceability': 0.52,
      'acousticness': 0.25,
    },
    bpm: bpm,
    arc: SkyArcPreview(
      id: 'slow_build',
      name: arcName,
      description: 'Gradual climb toward the front.',
      curve: const <double>[0.25, 0.4, 0.65, 0.85, 0.72],
    ),
    suggestedTheme: SkySuggestedTheme(
      id: 'storm_front',
      name: themeName,
      confidence: 0.88,
    ),
    attributions: const <SkyTransferAttribution>[
      SkyTransferAttribution(
        skyDim: 'pressure_trend_6h',
        sonicDim: 'valence',
        contribution: -0.28,
        direction: 'down',
        note: 'Falling barometer pulls the harmonic mood darker.',
      ),
    ],
    headline: 'Front closing — deeper minor-key pulse.',
    elapsedMs: 1.4,
  );
}

SkyForecastResult _sampleForecast({
  required SkyForecastClassification classification,
  required double bpmDelta,
  required double valenceDelta,
  required double slope6h,
  required String note,
}) {
  return SkyForecastResult(
    classification: classification,
    horizonHours: 6,
    pressureSlope3h: slope6h / 2,
    pressureSlope6h: slope6h,
    note: note,
    bpmCurrent: 112.0,
    bpmIn6h: 112.0 + bpmDelta,
    bpmDelta: bpmDelta,
    sonicDelta: <String, double>{
      'valence': valenceDelta,
      'energy': -0.05,
    },
    trajectory: const <ForecastTrajectoryPoint>[
      ForecastTrajectoryPoint(hoursAhead: 0, pressureHpa: 1012.0),
      ForecastTrajectoryPoint(hoursAhead: 3, pressureHpa: 1009.2),
      ForecastTrajectoryPoint(hoursAhead: 6, pressureHpa: 1006.4),
    ],
  );
}

List<Object?> _skySurfaceEnvelopes() => <Object?>[
      <String, Object?>{
        'createSurface': <String, Object?>{
          'surfaceId': 'sky-lab-test',
          'dataModel': <String, Object?>{
            'sky': <String, Object?>{
              'pressure_trend_6h': -0.25,
              'pressure_norm_deviation': -0.1,
              'temp_norm_deviation': 0.05,
              'sun_elevation': 0.4,
              'golden_hour_proximity': 0.5,
              'gust_variance': 0.3,
              'cloud_depth': 0.6,
              'precip_intensity': 0.2,
              'daylight_delta': 0.0,
              'stale': false,
              'notes': <Object?>['Barometer easing downward'],
            },
          },
          'components': <Object?>[
            <String, Object?>{
              'id': 'root',
              'componentProperties': <String, Object?>{
                'SkyDial': <String, Object?>{
                  'vector': <String, Object?>{'path': '/sky'},
                },
              },
            },
          ],
        },
      },
    ];

void main() {
  group('SkyLabApi contracts', () {
    test('normalises hPa/6h sliders to [-1, 1] and clamps out-of-range values',
        () {
      expect(SkySimulationRequest.hpaToNormalizedTrend(-12.0), -1.0);
      expect(SkySimulationRequest.hpaToNormalizedTrend(0.0), 0.0);
      expect(SkySimulationRequest.hpaToNormalizedTrend(6.0), 0.5);
      expect(SkySimulationRequest.hpaToNormalizedTrend(18.0), 1.0);
      expect(SkySimulationRequest.normalizedTrendToHpa(-0.5), -6.0);
    });

    test('POST /api/sky/simulate decodes SonicVector, BPM, arc, theme & driver',
        () async {
      Uri? capturedUri;
      Map<String, Object?>? capturedBody;

      final MockClient mock = MockClient((http.Request req) async {
        capturedUri = req.url;
        capturedBody = asJsonMap(jsonDecode(req.body));
        return http.Response(
          jsonEncode(<String, Object?>{
            'sky': <String, Object?>{'pressure_trend_6h': -0.5},
            'sky_summary': 'Falling pressure.',
            'sonic': <String, Object?>{'energy': 0.71, 'valence': 0.33},
            'bpm': 118.2,
            'arc': <String, Object?>{
              'id': 'storm_surge',
              'name': 'Storm Surge',
              'curve': <double>[0.3, 0.6, 0.9],
            },
            'suggested_theme': <String, Object?>{
              'id': 'storm_front',
              'name': 'Storm Front',
              'confidence': 0.91,
            },
            'attributions': <Object?>[
              <String, Object?>{
                'sky_dim': 'pressure_trend_6h',
                'sonic_dim': 'valence',
                'contribution': -0.31,
                'direction': 'down',
                'note': 'Rapid drop darkens valence.',
              },
            ],
            'elapsed_ms': 1.2,
          }),
          200,
          headers: const <String, String>{'content-type': 'application/json'},
        );
      });

      final SkyLabApi api = SkyLabApi(client: mock);
      final ApiResult<SkySimulationResult> result = await api.simulate(
        const SkySimulationRequest(
          pressureTrend6h: -0.5,
          goldenHourProximity: 0.6,
          gustVariance: 0.4,
        ),
      );

      expect(capturedUri?.path, '/api/sky/simulate');
      expect(capturedBody?['pressure_trend_6h'], -0.5);
      expect(capturedBody?['golden_hour_proximity'], 0.6);
      expect(capturedBody?['gust_variance'], 0.4);

      expect(result.isOk, isTrue);
      final SkySimulationResult sim = result.valueOrNull!;
      expect(sim.bpm, 118.2);
      expect(sim.arc.name, 'Storm Surge');
      expect(sim.suggestedTheme.name, 'Storm Front');
      expect(sim.topAttribution?.skyDim, 'pressure_trend_6h');
    });

    test('GET /api/sky/forecast decodes classification and 6h sonic shift',
        () async {
      final MockClient mock = MockClient((http.Request req) async {
        expect(req.url.path, '/api/sky/forecast');
        return http.Response(
          jsonEncode(<String, Object?>{
            'classification': 'front_approaching',
            'horizon_hours': 6,
            'pressure_slope_3h': -2.8,
            'pressure_slope_6h': -5.6,
            'note': 'Barometer dropping ahead of a cold front.',
            'trajectory': <Object?>[
              <String, Object?>{'hours_ahead': 0, 'pressure_hpa': 1013.0},
              <String, Object?>{'hours_ahead': 6, 'pressure_hpa': 1007.4},
            ],
            'sonic_shift': <String, Object?>{
              'bpm_current': 115.0,
              'bpm_in_6h': 107.5,
              'bpm_delta': -7.5,
              'delta': <String, Object?>{'valence': -0.14, 'energy': -0.08},
            },
          }),
          200,
          headers: const <String, String>{'content-type': 'application/json'},
        );
      });

      final SkyLabApi api = SkyLabApi(client: mock);
      final ApiResult<SkyForecastResult> res = await api.forecast(
        lat: 50.85,
        lon: 4.35,
      );

      expect(res.isOk, isTrue);
      final SkyForecastResult forecast = res.valueOrNull!;
      expect(
        forecast.classification,
        SkyForecastClassification.frontApproaching,
      );
      expect(forecast.bpmDelta, -7.5);
      expect(forecast.valenceDelta, -0.14);
      expect(forecast.trajectory.length, 2);
    });
  });

  group('SkyDial What-If Sky Lab UI & debounce', () {
    testWidgets(
      'debounces rapid slider scrubs (<= 120ms) into a single simulate call '
      'and renders live BPM, ArcShape, theme chip & attribution',
      (WidgetTester tester) async {
        await tester.binding.setSurfaceSize(const Size(430, 1100));
        addTearDown(() => tester.binding.setSurfaceSize(null));

        final List<SkySimulationRequest> calls = <SkySimulationRequest>[];
        final A2uiCatalog catalog = buildBarogrooveCatalog().merge(
          <String, A2uiComponentBuilder>{
            'SkyDial': (A2uiNode node) => SkyDialComponent(
                  node: node,
                  debounceDuration: const Duration(milliseconds: 100),
                  onSimulate: (SkySimulationRequest req) async {
                    calls.add(req);
                    return ApiOk<SkySimulationResult>(_sampleSimulation());
                  },
                ),
          },
        );
        final A2uiSurfaceController controller = A2uiSurfaceController(
          surfaceId: 'sky-lab-test',
          catalog: catalog,
        )..applyAll(A2uiMessage.parseBatch(_skySurfaceEnvelopes()));

        await tester.pumpWidget(
          MaterialApp(
            theme: BgTheme.light(),
            home: Scaffold(
              body: SingleChildScrollView(
                child: A2uiSurfaceView(controller: controller),
              ),
            ),
          ),
        );

        // Lab toggle meets >= 48x48dp mobile touch target.
        final Size toggleSize =
            tester.getSize(find.byKey(ForgeKeys.skyLabToggle));
        expect(toggleSize.width, greaterThanOrEqualTo(48));
        expect(toggleSize.height, greaterThanOrEqualTo(48));

        await tester.tap(find.byKey(ForgeKeys.skyLabToggle));
        await tester.pumpAndSettle();
        expect(find.byKey(ForgeKeys.skyLabPanel), findsOneWidget);

        // Rapidly scrub two sliders within 50ms (< 100ms debounce).
        final Slider pressureSlider = tester.widget<Slider>(
          find.byKey(ForgeKeys.skyLabPressureSlider),
        );
        pressureSlider.onChanged!(-9.0);
        await tester.pump(const Duration(milliseconds: 40));

        final Slider goldenSlider = tester.widget<Slider>(
          find.byKey(ForgeKeys.skyLabGoldenHourSlider),
        );
        goldenSlider.onChanged!(0.85);
        await tester.pump(const Duration(milliseconds: 40));

        final Slider gustSlider = tester.widget<Slider>(
          find.byKey(ForgeKeys.skyLabGustSlider),
        );
        gustSlider.onChanged!(0.7);

        // Still inside debounce window: zero calls fired yet.
        expect(calls, isEmpty);

        // Advance past the 100ms debounce window.
        await tester.pump(const Duration(milliseconds: 110));
        await tester.pumpAndSettle();

        expect(calls.length, 1);
        expect(calls.single.pressureTrend6h, closeTo(-0.75, 0.001));
        expect(calls.single.goldenHourProximity, closeTo(0.85, 0.001));
        expect(calls.single.gustVariance, closeTo(0.7, 0.001));

        // Live preview displays BPM, ArcShape, theme chip, SonicVector, attribution.
        expect(find.byKey(ForgeKeys.skyLabPreview), findsOneWidget);
        expect(find.text('114.5 BPM'), findsOneWidget);
        expect(find.text('Arc: Slow Build'), findsOneWidget);
        expect(find.text('Theme: Storm Front'), findsOneWidget);
        expect(
          find.textContaining('Top driver: pressure_trend_6h → valence'),
          findsOneWidget,
        );

        // RepaintBoundary isolates CustomPaint canvases.
        expect(
          find.ancestor(
            of: find.byType(CustomPaint),
            matching: find.byType(RepaintBoundary),
          ),
          findsWidgets,
        );

        // Reset restores live bound values and hides the preview.
        await tester.tap(find.byKey(ForgeKeys.skyLabResetButton));
        await tester.pumpAndSettle();
        expect(find.byKey(ForgeKeys.skyLabPreview), findsNothing);
      },
    );
  });

  group('SkyForecastBanner states & ForgeSkyBlock integration', () {
    for (final (
      SkyForecastClassification classification,
      String expectedTitle,
      double bpmDelta,
      double valenceDelta,
      double slope,
      ThemeData theme,
    ) in <(
      SkyForecastClassification,
      String,
      double,
      double,
      double,
      ThemeData,
    )>[
      (
        SkyForecastClassification.frontApproaching,
        'Storm approaching',
        -7.2,
        -0.14,
        -5.8,
        BgTheme.light(),
      ),
      (
        SkyForecastClassification.clearingRidge,
        'Clearing ridge',
        5.4,
        0.12,
        4.6,
        BgTheme.dark(),
      ),
      (
        SkyForecastClassification.steady,
        'Steady barometer',
        0.0,
        0.0,
        0.2,
        BgTheme.light(),
      ),
    ]) {
      testWidgets(
        'renders ${classification.id} in ${theme.brightness.name} mode '
        'with 6h BPM & valence delta',
        (WidgetTester tester) async {
          final SkyForecastResult forecast = _sampleForecast(
            classification: classification,
            bpmDelta: bpmDelta,
            valenceDelta: valenceDelta,
            slope6h: slope,
            note: 'Projected 6h barometric shift.',
          );

          await tester.pumpWidget(
            ProviderScope(
              overrides: <Override>[
                healthProvider
                    .overrideWith((Ref ref) async => HealthStatus.unknown),
                skyForecastProvider
                    .overrideWith((Ref ref) async => forecast),
              ],
              child: MaterialApp(
                theme: theme,
                home: const Scaffold(
                  body: Padding(
                    padding: EdgeInsets.all(16),
                    child: ForgeSkyBlock(
                      reading: ForgeSkyReading(
                        trendDisplay: '-4.2 hPa',
                        trendTone: 'falling',
                        trendCaption: 'falling',
                        tempDisplay: '11.4 °C',
                        lightDisplay: '14.0°',
                      ),
                      dial: SizedBox(height: 120),
                    ),
                  ),
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();

          expect(find.byType(SkyForecastBanner), findsOneWidget);
          expect(find.byKey(ForgeKeys.forecastBanner), findsOneWidget);
          expect(find.text(expectedTitle), findsOneWidget);
          expect(find.text('6H LOOKAHEAD'), findsOneWidget);
          expect(find.text('6H BPM'), findsOneWidget);
          expect(find.text('6H VALENCE'), findsOneWidget);
          expect(
            find.ancestor(
              of: find.byType(CustomPaint),
              matching: find.byType(RepaintBoundary),
            ),
            findsWidgets,
          );
          expect(tester.takeException(), isNull);
        },
      );
    }
  });
}
