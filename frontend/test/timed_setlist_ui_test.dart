/// Unit and widget tests for Wave 6A:
///   * Timed Setlist controls (`duration_min` 15..180, `front_eta_min` 0..180),
///     live arc peak minute marker, and forge request builders
///   * "Flip the Barometer" 1-tap rising-vs-falling compare card + honest
///     offline degradation (zero fabricated metrics)
///   * Deep-link scenario routing (`/?screen=forge&scenario=falling|rising|steady`)
///   * Playback & accessibility clarity (Spotify/preview badge, Space/Arrow
///     hints, Semantics, >= 48x48dp touch targets)
///   * 390x844 Light & Dark viewport verification without RenderFlex overflow
library;

import 'package:barogroove/api/client.dart';
import 'package:barogroove/api/models.dart';
import 'package:barogroove/app_theme.dart';
import 'package:barogroove/auth/auth_service.dart';
import 'package:barogroove/providers.dart';
import 'package:barogroove/screens/shell.dart';
import 'package:barogroove/screens/widgets/console/barometer_compare_card.dart';
import 'package:barogroove/screens/widgets/console/forge_sky_block.dart';
import 'package:barogroove/screens/widgets/console/forge_sky_reading.dart';
import 'package:barogroove/screens/widgets/console/sky_lab_api.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

const Size _phoneSize = Size(390, 844);

const ForgeSkyReading _sampleReading = ForgeSkyReading(
  trendDisplay: '-4.2 hPa',
  trendTone: 'falling',
  trendCaption: 'falling',
  tempDisplay: '11.4 °C',
  lightDisplay: '14.0°',
);

const List<Widget> _stubDestinations = <Widget>[
  Center(key: ValueKey<String>('stub-forge'), child: Text('Stub Forge')),
  Center(key: ValueKey<String>('stub-set'), child: Text('Stub Set')),
  Center(key: ValueKey<String>('stub-almanac'), child: Text('Stub Almanac')),
  Center(key: ValueKey<String>('stub-dataviz'), child: Text('Stub DataViz')),
  Center(key: ValueKey<String>('stub-settings'), child: Text('Stub Settings')),
];

SkySimulationResult _simResult({
  required double bpm,
  required String arcName,
  required String themeName,
  required double valence,
}) {
  return SkySimulationResult(
    sky: const <String, double>{'pressure_trend_6h': -0.75},
    sonic: <String, double>{'valence': valence, 'energy': 0.62},
    bpm: bpm,
    arc: SkyArcPreview(
      id: arcName.toLowerCase().replaceAll(' ', '_'),
      name: arcName,
      curve: const <double>[0.3, 0.55, 0.85, 0.65],
    ),
    suggestedTheme: SkySuggestedTheme(
      id: themeName.toLowerCase().replaceAll(' ', '_'),
      name: themeName,
      confidence: 0.9,
    ),
  );
}

ForgeResult _sampleForgeResult({
  String? spotifyUri,
  String? sinkExternalUrl,
  bool emptyTracks = false,
}) {
  final List<ScoredTrack> tracks = emptyTracks
      ? const <ScoredTrack>[]
      : <ScoredTrack>[
          ScoredTrack(
            track: Track(
              title: 'Storm Echoes',
              artist: 'Baro Quartet',
              album: 'Isobars',
              durationMs: 240000,
              tags: const <String>['ambient'],
              spotifyUri: spotifyUri,
            ),
            score: 0.92,
            sonicDistance: 0.08,
            tasteAffinity: 0.88,
            corridorFit: 0.91,
            novelty: 0.45,
            role: 'opener',
            position: 1,
            why: 'Matches falling pressure.',
          ),
        ];

  return ForgeResult(
    degraded: const <String>[],
    playlist: Playlist(
      id: 'pl-w6a-1',
      title: 'Falling Pressure Session',
      subtitle: '60m timed set',
      tracks: tracks,
      sky: const SkyVector(
        pressureTrend6h: -0.75,
        pressureNormDeviation: -0.4,
        tempNormDeviation: 0.1,
        sunElevation: 0.25,
        goldenHourProximity: 0.6,
        gustVariance: 0.5,
        cloudDepth: 0.8,
        precipIntensity: 0.4,
        daylightDelta: -0.1,
        observedAt: '2026-12-20T18:00:00Z',
        stale: false,
        notes: <String>[],
      ),
      sonicTarget: const SonicVector(
        valence: 0.35,
        energy: 0.62,
        tempo: 0.48,
        acousticness: 0.3,
        density: 0.65,
        grit: 0.4,
        spatiality: 0.72,
      ),
      themeId: 'storm_front',
      genreId: 'electronic',
      rationale: const Rationale(
        headline: 'Front closing',
        body: 'Weighted low-end arc.',
        skyReading: <String>['Pressure falling'],
        sonicMoves: <String>['Slower pulse'],
        tasteNote: 'Anchored to taste.',
        confidence: 0.88,
        degraded: <String>[],
      ),
      createdAt: '2026-12-20T18:00:00Z',
      sink: PlaylistSink(
        kind: sinkExternalUrl != null ? 'spotify' : 'm3u',
        ok: true,
        externalUrl: sinkExternalUrl,
      ),
    ),
  );
}

void main() {
  group('TimedSetlistConfig & forge request builders', () {
    test('clamps duration_min (15..180) and front_eta_min (0..180)', () {
      const TimedSetlistConfig low = TimedSetlistConfig(
        enabled: true,
        durationMin: 5,
        frontEtaMin: -10,
      );
      expect(low.clampedDurationMin, 15);
      expect(low.clampedFrontEtaMin, 0);
      expect(low.peakFraction, closeTo(0.12, 0.0001));
      expect(low.peakMinute, 2);

      const TimedSetlistConfig high = TimedSetlistConfig(
        enabled: true,
        durationMin: 240,
        frontEtaMin: 220,
      );
      expect(high.clampedDurationMin, 180);
      expect(high.clampedFrontEtaMin, 180);
      expect(high.peakFraction, closeTo(0.90, 0.0001));
      expect(high.peakMinute, 162);
    });

    test('buildTimedForgeRequestJson includes timed fields only when enabled',
        () {
      const ForgeRequest base = ForgeRequest(
        lat: 50.8503,
        lon: 4.3517,
        themeId: 'storm_front',
      );
      const TimedSetlistConfig disabled = TimedSetlistConfig(enabled: false);
      final Map<String, Object?> disabledJson =
          base.toTimedJson(disabled);
      expect(disabledJson.containsKey('duration_min'), isFalse);
      expect(disabledJson.containsKey('front_eta_min'), isFalse);

      const TimedSetlistConfig enabled = TimedSetlistConfig(
        enabled: true,
        durationMin: 75,
        frontEtaMin: 45,
      );
      final Map<String, Object?> enabledJson =
          buildTimedForgeRequestJson(base, enabled);
      expect(enabledJson['duration_min'], 75);
      expect(enabledJson['front_eta_min'], 45);
      expect(enabledJson['theme_id'], 'storm_front');
    });

    test('SkySimulationRequest serialises clamped duration_min & front_eta_min',
        () {
      const SkySimulationRequest req = SkySimulationRequest(
        pressureTrend6h: -0.5,
        durationMin: 90,
        frontEtaMin: 50,
      );
      final Map<String, Object?> json = req.toJson();
      expect(json['duration_min'], 90);
      expect(json['front_eta_min'], 50);
    });
  });

  group('TimedSetlistControls & BarometerCompareCard at 390x844 (Light & Dark)',
      () {
    for (final (String modeName, ThemeData theme) in <(String, ThemeData)>[
      ('light', BgTheme.light()),
      ('dark', BgTheme.dark()),
    ]) {
      testWidgets(
        'renders timed setlist controls, peak marker & compare card in '
        '$modeName mode without RenderFlex overflow',
        (WidgetTester tester) async {
          tester.view.physicalSize = _phoneSize;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(tester.view.reset);

          final List<SkySimulationRequest> captured = <SkySimulationRequest>[];

          await tester.pumpWidget(
            ProviderScope(
              overrides: <Override>[
                healthProvider
                    .overrideWith((Ref ref) async => HealthStatus.unknown),
                skyForecastProvider.overrideWith((Ref ref) async => null),
              ],
              child: MaterialApp(
                theme: theme,
                home: Scaffold(
                  body: SingleChildScrollView(
                    padding: const EdgeInsets.all(BgSpace.md),
                    child: ForgeSkyBlock(
                      reading: _sampleReading,
                      dial: const SizedBox(height: 120),
                      onSimulateCompare: (SkySimulationRequest req) async {
                        captured.add(req);
                        if (req.scenario == 'front_collapse') {
                          return ApiOk<SkySimulationResult>(
                            _simResult(
                              bpm: 102.4,
                              arcName: 'Storm Surge',
                              themeName: 'Storm Front',
                              valence: 0.31,
                            ),
                          );
                        }
                        return ApiOk<SkySimulationResult>(
                          _simResult(
                            bpm: 121.6,
                            arcName: 'Morning Ridge',
                            themeName: 'Golden Hour',
                            valence: 0.74,
                          ),
                        );
                      },
                    ),
                  ),
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();

          // Touch targets meet >= 48x48dp.
          final Size compareSize =
              tester.getSize(find.byKey(BarometerCompareKeys.compareButton));
          expect(compareSize.width, greaterThanOrEqualTo(48));
          expect(compareSize.height, greaterThanOrEqualTo(48));

          // Enable timed setlist controls.
          await tester.tap(find.byKey(TimedSetlistKeys.toggle));
          await tester.pumpAndSettle();

          expect(find.byKey(TimedSetlistKeys.durationSlider), findsOneWidget);
          expect(find.byKey(TimedSetlistKeys.frontEtaSlider), findsOneWidget);
          expect(find.byKey(TimedSetlistKeys.peakMarker), findsOneWidget);
          expect(
            find.ancestor(
              of: find.byType(CustomPaint),
              matching: find.byType(RepaintBoundary),
            ),
            findsWidgets,
          );

          // Adjust duration to 90m and front ETA to 45m -> peak at +45 min.
          final Slider durSlider = tester.widget<Slider>(
            find.byKey(TimedSetlistKeys.durationSlider),
          );
          durSlider.onChanged!(90);
          await tester.pumpAndSettle();

          final Slider etaSlider = tester.widget<Slider>(
            find.byKey(TimedSetlistKeys.frontEtaSlider),
          );
          etaSlider.onChanged!(45);
          await tester.pumpAndSettle();

          expect(find.text('Peak at +45 min of 90 min'), findsOneWidget);

          // 1-tap Flip the Barometer comparison calls /api/sky/simulate twice.
          await tester.ensureVisible(
            find.byKey(BarometerCompareKeys.compareButton),
          );
          await tester.tap(find.byKey(BarometerCompareKeys.compareButton));
          await tester.pumpAndSettle();

          expect(captured.length, 2);
          expect(captured[0].durationMin, 90);
          expect(captured[0].frontEtaMin, 45);
          expect(find.byKey(BarometerCompareKeys.fallingColumn), findsOneWidget);
          expect(find.byKey(BarometerCompareKeys.risingColumn), findsOneWidget);
          expect(find.text('102.4 BPM'), findsOneWidget);
          expect(find.text('121.6 BPM'), findsOneWidget);

          // Applying falling scenario updates forgeSelectionProvider.
          await tester.ensureVisible(
            find.byKey(BarometerCompareKeys.applyFallingButton),
          );
          await tester.tap(find.byKey(BarometerCompareKeys.applyFallingButton));
          await tester.pumpAndSettle();

          final ProviderContainer container = ProviderScope.containerOf(
            tester.element(find.byType(MaterialApp)),
          );
          expect(
            container.read(forgeSelectionProvider).scenario,
            'front_collapse',
          );
          expect(tester.takeException(), isNull);
        },
      );
    }

    testWidgets(
      'BarometerCompareCard degrades honestly offline with zero fabricated metrics',
      (WidgetTester tester) async {
        tester.view.physicalSize = _phoneSize;
        tester.view.devicePixelRatio = 1.0;
        addTearDown(tester.view.reset);

        await tester.pumpWidget(
          ProviderScope(
            child: MaterialApp(
              theme: BgTheme.dark(),
              home: Scaffold(
                body: Padding(
                  padding: const EdgeInsets.all(BgSpace.md),
                  child: BarometerCompareCard(
                    onSimulate: (SkySimulationRequest _) async =>
                        const ApiFailure<SkySimulationResult>(
                      message: 'Offline in test',
                      kind: ApiFailureKind.network,
                    ),
                  ),
                ),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();

        await tester.tap(find.byKey(BarometerCompareKeys.compareButton));
        await tester.pumpAndSettle();

        expect(find.byKey(BarometerCompareKeys.offlineNotice), findsOneWidget);
        expect(find.byKey(BarometerCompareKeys.fallingColumn), findsNothing);
        expect(find.byKey(BarometerCompareKeys.risingColumn), findsNothing);
        expect(find.textContaining('BPM'), findsNothing);

        final Size retrySize =
            tester.getSize(find.byKey(BarometerCompareKeys.retryButton));
        expect(retrySize.width, greaterThanOrEqualTo(48));
        expect(retrySize.height, greaterThanOrEqualTo(48));
        expect(tester.takeException(), isNull);
      },
    );
  });

  group('Deep-link ?scenario= support in shell.dart', () {
    test('maps falling, rising, steady and sanitises unknown values', () {
      expect(resolveScenarioFromQuery('falling'), 'front_collapse');
      expect(resolveScenarioFromQuery(' RISING '), 'ridge_building');
      expect(resolveScenarioFromQuery('Steady'), 'flat_grey');
      expect(resolveScenarioFromQuery('front_collapse'), 'front_collapse');
      expect(resolveScenarioFromQuery(''), isNull);
      expect(resolveScenarioFromQuery(null), isNull);
      expect(resolveScenarioFromQuery('<script>alert(1)</script>'), isNull);
      expect(
        scenarioFromUri(
          Uri.parse('https://bg.netdev.be/?screen=forge&scenario=falling'),
        ),
        'front_collapse',
      );
    });

    testWidgets('boots to Forge with falling scenario applied to provider',
        (WidgetTester tester) async {
      tester.view.physicalSize = _phoneSize;
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);

      await tester.pumpWidget(
        ProviderScope(
          overrides: <Override>[
            authStateProvider
                .overrideWith((Ref ref) => Stream<BgUser?>.value(null)),
            healthProvider.overrideWith(
              (Ref ref) async => const HealthStatus(
                status: 'ok',
                capabilities: <String, bool>{},
                degraded: <String>[],
              ),
            ),
            pairingStatusProvider
                .overrideWith((Ref ref) async => PairingStatus.none),
          ],
          child: MaterialApp(
            theme: BgTheme.light(),
            home: AppShell(
              initialUri: Uri.parse(
                'https://bg.netdev.be/?screen=forge&scenario=falling',
              ),
              destinationsOverride: _stubDestinations,
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      final ProviderContainer container = ProviderScope.containerOf(
        tester.element(find.byType(MaterialApp)),
      );
      expect(container.read(forgeSelectionProvider).scenario, 'front_collapse');
      final IndexedStack stack =
          tester.widget<IndexedStack>(find.byType(IndexedStack));
      expect(stack.index, BgDestination.forge.index);
      expect(tester.takeException(), isNull);
    });
  });

  group('Playback & accessibility clarity in AppShell at 390x844', () {
    test('resolvePlaybackAvailability reports honest Spotify/preview state',
        () {
      expect(
        resolvePlaybackAvailability(
          _sampleForgeResult(spotifyUri: 'spotify:track:abc123').playlist,
        ),
        PlaybackAvailability.spotifyReady,
      );
      expect(
        resolvePlaybackAvailability(_sampleForgeResult().playlist),
        PlaybackAvailability.previewOnly,
      );
      expect(
        resolvePlaybackAvailability(
          _sampleForgeResult(emptyTracks: true).playlist,
        ),
        PlaybackAvailability.unavailable,
      );
    });

    for (final (String modeName, ThemeData theme) in <(String, ThemeData)>[
      ('light', BgTheme.light()),
      ('dark', BgTheme.dark()),
    ]) {
      testWidgets(
        'mini player renders honest availability badge, shortcut hint & '
        '>= 48x48dp deck button in $modeName mode without overflow',
        (WidgetTester tester) async {
          tester.view.physicalSize = _phoneSize;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(tester.view.reset);

          await tester.pumpWidget(
            ProviderScope(
              overrides: <Override>[
                authStateProvider
                    .overrideWith((Ref ref) => Stream<BgUser?>.value(null)),
                healthProvider.overrideWith(
                  (Ref ref) async => const HealthStatus(
                    status: 'ok',
                    capabilities: <String, bool>{},
                    degraded: <String>[],
                  ),
                ),
                pairingStatusProvider
                    .overrideWith((Ref ref) async => PairingStatus.none),
                lastForgeProvider.overrideWith(
                  (Ref ref) => _sampleForgeResult(),
                ),
              ],
              child: MaterialApp(
                theme: theme,
                home: AppShell(
                  initialUri: Uri.parse('https://bg.netdev.be/?screen=forge'),
                  destinationsOverride: _stubDestinations,
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();

          expect(find.byKey(ShellPlaybackKeys.miniPlayerBar), findsOneWidget);
          expect(
            find.byKey(ShellPlaybackKeys.availabilityBadge),
            findsOneWidget,
          );
          expect(find.text('Preview only'), findsOneWidget);
          expect(find.byKey(ShellPlaybackKeys.shortcutHint), findsOneWidget);

          final Size deckSize =
              tester.getSize(find.byKey(ShellPlaybackKeys.openDeckButton));
          expect(deckSize.width, greaterThanOrEqualTo(48));
          expect(deckSize.height, greaterThanOrEqualTo(48));
          expect(tester.takeException(), isNull);
        },
      );
    }
  });
}
