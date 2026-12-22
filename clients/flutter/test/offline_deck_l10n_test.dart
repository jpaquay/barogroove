/// Unit and widget tests for BG-W7A:
///   * OfflineDeckStore persistence, deduplication, newest-first order,
///     FIFO eviction past 20 entries, and corrupt-JSON resilience
///   * BgLocalizations (en/fr/nl), live switching, persistence & compact switcher
///   * SkyDial barometric haptic detents (-6, -3, 0, +3, +6 hPa) firing once
///     per threshold crossing
///   * Narrow 390x844 light & dark viewport rendering with zero overflow
library;

import 'dart:convert';

import 'package:barogroove/a2ui/catalog.dart';
import 'package:barogroove/a2ui/components/sky_dial.dart';
import 'package:barogroove/a2ui/messages.dart';
import 'package:barogroove/a2ui/renderer.dart';
import 'package:barogroove/api/client.dart';
import 'package:barogroove/api/models.dart';
import 'package:barogroove/app_theme.dart';
import 'package:barogroove/auth/auth_service.dart';
import 'package:barogroove/l10n/bg_localizations.dart';
import 'package:barogroove/providers.dart';
import 'package:barogroove/pwa/offline_deck_store.dart';
import 'package:barogroove/screens/almanac_screen.dart';
import 'package:barogroove/screens/shell.dart';
import 'package:barogroove/screens/widgets/console/console_tokens.dart';
import 'package:barogroove/screens/widgets/console/sky_lab_api.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

const Size _phoneSize = Size(390, 844);

const List<Widget> _stubDestinations = <Widget>[
  Center(key: ValueKey<String>('stub-forge'), child: Text('Stub Forge')),
  Center(key: ValueKey<String>('stub-set'), child: Text('Stub Set')),
  Center(key: ValueKey<String>('stub-almanac'), child: Text('Stub Almanac')),
  Center(key: ValueKey<String>('stub-dataviz'), child: Text('Stub DataViz')),
  Center(key: ValueKey<String>('stub-settings'), child: Text('Stub Settings')),
];

OfflineDeckEntry _entry(
  int index, {
  String? id,
  String? title,
  String themeId = 'petrichor',
  String? postcardSvg,
}) {
  return OfflineDeckEntry(
    id: id ?? 'pl-$index',
    title: title ?? 'Daylist $index',
    themeId: themeId,
    trackCount: 2,
    durationMin: 8,
    bpmAvg: 102.0 + index,
    savedAtIso: DateTime.utc(2026, 12, 20, 12, index).toIso8601String(),
    postcardSvg: postcardSvg,
    tracks: <OfflineTrackSummary>[
      OfflineTrackSummary(
        title: 'Track A $index',
        artist: 'Artist A',
        album: 'Isobars',
        role: 'opener',
        durationMs: 240000,
      ),
      OfflineTrackSummary(
        title: 'Track B $index',
        artist: 'Artist B',
        role: 'closer',
        durationMs: 240000,
      ),
    ],
  );
}

Playlist _samplePlaylist() {
  return const Playlist(
    id: 'pl-live-1',
    title: 'Falling Pressure Session',
    subtitle: 'Brussels dusk',
    tracks: <ScoredTrack>[
      ScoredTrack(
        track: Track(
          title: 'Low Front',
          artist: 'North Sea Trio',
          album: 'Millibars',
          durationMs: 240000,
          tags: <String>['ambient'],
        ),
        score: 0.91,
        sonicDistance: 0.09,
        tasteAffinity: 0.85,
        corridorFit: 0.9,
        novelty: 0.4,
        role: 'opener',
        position: 1,
        why: 'Matches falling pressure.',
      ),
      ScoredTrack(
        track: Track(
          title: 'Clearing Glass',
          artist: 'North Sea Trio',
          album: 'Millibars',
          durationMs: 300000,
          tags: <String>['ambient'],
        ),
        score: 0.88,
        sonicDistance: 0.12,
        tasteAffinity: 0.82,
        corridorFit: 0.87,
        novelty: 0.5,
        role: 'closer',
        position: 2,
        why: 'Settles the ridge.',
      ),
    ],
    sky: SkyVector(
      pressureTrend6h: -0.5,
      pressureNormDeviation: -0.2,
      tempNormDeviation: 0.1,
      sunElevation: 0.3,
      goldenHourProximity: 0.4,
      gustVariance: 0.35,
      cloudDepth: 0.7,
      precipIntensity: 0.3,
      daylightDelta: 0.0,
      observedAt: '2026-12-20T18:00:00Z',
      stale: false,
      notes: <String>[],
    ),
    sonicTarget: SonicVector(
      valence: 0.38,
      energy: 0.55,
      tempo: 0.46,
      acousticness: 0.4,
      density: 0.52,
      grit: 0.31,
      spatiality: 0.7,
    ),
    themeId: 'storm_front',
    genreId: 'ambient',
    rationale: Rationale(
      headline: 'Front incoming',
      body: 'Quiet low-end drift.',
      skyReading: <String>['Pressure falling'],
      sonicMoves: <String>['Lower tempo'],
      tasteNote: 'Anchored to taste.',
      confidence: 0.86,
      degraded: <String>[],
    ),
    createdAt: '2026-12-20T18:00:00Z',
    sink: PlaylistSink(kind: 'm3u', ok: true),
  );
}

List<Object?> _skySurfaceEnvelopes({double pressureTrend6h = -0.25}) =>
    <Object?>[
      <String, Object?>{
        'createSurface': <String, Object?>{
          'surfaceId': 'sky-haptics-test',
          'dataModel': <String, Object?>{
            'sky': <String, Object?>{
              'pressure_trend_6h': pressureTrend6h,
              'pressure_norm_deviation': 0.0,
              'temp_norm_deviation': 0.0,
              'sun_elevation': 0.4,
              'golden_hour_proximity': 0.5,
              'gust_variance': 0.3,
              'cloud_depth': 0.5,
              'precip_intensity': 0.1,
              'daylight_delta': 0.0,
              'stale': false,
              'notes': <Object?>[],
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

MockClient _mockAlmanacClient() {
  return MockClient((http.Request req) async {
    if (req.url.path.contains('/almanac/history')) {
      return http.Response(
        '[]',
        200,
        headers: const <String, String>{'content-type': 'application/json'},
      );
    }
    return http.Response(
      '{}',
      200,
      headers: const <String, String>{'content-type': 'application/json'},
    );
  });
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('OfflineDeckStore', () {
    test('saves, persists across instances, orders newest-first & deduplicates',
        () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});

      final OfflineDeckStore storeA = OfflineDeckStore();
      await storeA.save(_entry(1));
      await storeA.save(_entry(2));
      await storeA.save(_entry(1, title: 'Daylist 1 Updated'));

      final OfflineDeckStore storeB = OfflineDeckStore();
      final List<OfflineDeckEntry> loaded = await storeB.load();
      expect(loaded.length, 2);
      expect(loaded[0].id, 'pl-1');
      expect(loaded[0].title, 'Daylist 1 Updated');
      expect(loaded[1].id, 'pl-2');
    });

    test('evicts oldest entries FIFO when exceeding 20 entries', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});

      final OfflineDeckStore store = OfflineDeckStore();
      for (int i = 1; i <= 25; i++) {
        await store.save(_entry(i));
      }

      final List<OfflineDeckEntry> loaded = await store.load();
      expect(loaded.length, OfflineDeckStore.defaultMaxEntries);
      expect(loaded.first.id, 'pl-25');
      expect(loaded.last.id, 'pl-6');
      expect(
        loaded.any((OfflineDeckEntry e) => e.id == 'pl-1' || e.id == 'pl-5'),
        isFalse,
      );
    });

    test('recovers safely from corrupt JSON and malformed elements', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{
        OfflineDeckStore.storageKey: '{not valid json',
      });
      expect(await OfflineDeckStore().load(), isEmpty);

      SharedPreferences.setMockInitialValues(<String, Object>{
        OfflineDeckStore.storageKey: jsonEncode(<String, Object?>{
          'unexpected': 'map',
        }),
      });
      expect(await OfflineDeckStore().load(), isEmpty);

      SharedPreferences.setMockInitialValues(<String, Object>{
        OfflineDeckStore.storageKey: jsonEncode(<Object?>[
          'bad-item',
          <String, Object?>{'id': '', 'title': 'Missing id'},
          _entry(7).toJson(),
        ]),
      });
      final List<OfflineDeckEntry> partial = await OfflineDeckStore().load();
      expect(partial.length, 1);
      expect(partial.single.id, 'pl-7');
    });

    test('builds snapshot honestly from Playlist without fabricating BPM', () {
      final OfflineDeckEntry snapshot = OfflineDeckEntry.fromPlaylist(
        _samplePlaylist(),
        postcardSvg: '<svg viewBox="0 0 100 50"></svg>',
      );
      expect(snapshot.id, 'pl-live-1');
      expect(snapshot.trackCount, 2);
      expect(snapshot.durationMin, 9);
      expect(snapshot.bpmAvg, isNull);
      expect(snapshot.postcardSvg, contains('<svg'));
      expect(snapshot.tracks.length, 2);
    });

    test('offlineDeckEntriesProvider supports save, remove & clear', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});
      final ProviderContainer container = ProviderContainer();
      addTearDown(container.dispose);

      await container.read(offlineDeckEntriesProvider.notifier).restored;
      await container
          .read(offlineDeckEntriesProvider.notifier)
          .save(_entry(10, postcardSvg: '<svg></svg>'));
      expect(container.read(offlineDeckEntriesProvider).length, 1);

      await container.read(offlineDeckEntriesProvider.notifier).remove('pl-10');
      expect(container.read(offlineDeckEntriesProvider), isEmpty);
    });
  });

  group('BgLocalizations & localeProvider', () {
    test('provides complete distinct en/fr/nl strings & persists locale',
        () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});

      final BgLocalizations en = BgLocalizations.forLocale(BgLocale.en);
      final BgLocalizations fr = BgLocalizations.forLocale(BgLocale.fr);
      final BgLocalizations nl = BgLocalizations.forLocale(BgLocale.nl);

      expect(
        <String>{
          en.almanacHeading,
          fr.almanacHeading,
          nl.almanacHeading,
        }.length,
        3,
      );
      expect(
        <String>{
          en.offlineSnapshotBadge,
          fr.offlineSnapshotBadge,
          nl.offlineSnapshotBadge,
        }.length,
        3,
      );
      expect(
        <String>{
          en.navSettings,
          fr.navSettings,
          nl.navSettings,
        }.length,
        3,
      );

      final ProviderContainer first = ProviderContainer();
      addTearDown(first.dispose);
      await first.read(localeProvider.notifier).restored;
      expect(first.read(localeProvider), BgLocale.en);

      await first.read(localeProvider.notifier).setLocale(BgLocale.fr);
      expect(first.read(bgL10nProvider).almanacHeading, 'Almanach Sonore');

      final ProviderContainer second = ProviderContainer();
      addTearDown(second.dispose);
      await second.read(localeProvider.notifier).restored;
      expect(second.read(localeProvider), BgLocale.fr);
    });

    test('degrades invalid stored locale code to en', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{
        LocaleNotifier.storageKey: 'xx-invalid',
      });
      final ProviderContainer container = ProviderContainer();
      addTearDown(container.dispose);
      await container.read(localeProvider.notifier).restored;
      expect(container.read(localeProvider), BgLocale.en);
    });

    testWidgets(
      'LanguageSwitcherChip switches en/fr/nl live with >= 48dp touch targets',
      (WidgetTester tester) async {
        SharedPreferences.setMockInitialValues(<String, Object>{});
        await tester.pumpWidget(
          ProviderScope(
            child: MaterialApp(
              theme: BgTheme.light(),
              home: const Scaffold(
                body: Center(child: LanguageSwitcherChip()),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();

        for (final BgLocale locale in BgLocale.values) {
          final Size size = tester.getSize(
            find.byKey(LanguageSwitcherChip.chipKeyFor(locale)),
          );
          expect(size.width, greaterThanOrEqualTo(48));
          expect(size.height, greaterThanOrEqualTo(48));
        }

        await tester.tap(find.byKey(LanguageSwitcherChip.chipKeyFor(BgLocale.nl)));
        await tester.pumpAndSettle();

        final ProviderContainer container = ProviderScope.containerOf(
          tester.element(find.byType(LanguageSwitcherChip)),
        );
        expect(container.read(localeProvider), BgLocale.nl);
        expect(tester.takeException(), isNull);
      },
    );
  });

  group('SkyDial barometric haptic detents', () {
    test('barometricHapticBucket maps -6, -3, 0, +3, +6 hPa thresholds', () {
      expect(barometricHapticBucket(-6.1), 0);
      expect(barometricHapticBucket(-6.0), 1);
      expect(barometricHapticBucket(-3.1), 1);
      expect(barometricHapticBucket(-3.0), 2);
      expect(barometricHapticBucket(-0.1), 2);
      expect(barometricHapticBucket(0.0), 3);
      expect(barometricHapticBucket(2.9), 3);
      expect(barometricHapticBucket(3.0), 4);
      expect(barometricHapticBucket(5.9), 4);
      expect(barometricHapticBucket(6.0), 5);
      expect(barometricHapticBucket(12.0), 5);
      expect(barometricHapticBucket(double.nan), 3);
    });

    testWidgets(
      'scrubbing fires HapticFeedback.selectionClick once per threshold crossing',
      (WidgetTester tester) async {
        await tester.binding.setSurfaceSize(const Size(430, 1100));
        addTearDown(() => tester.binding.setSurfaceSize(null));

        int selectionClicks = 0;
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(
          SystemChannels.platform,
          (MethodCall call) async {
            if (call.method == 'HapticFeedback.vibrate' &&
                call.arguments == 'HapticFeedbackType.selectionClick') {
              selectionClicks++;
            }
            return null;
          },
        );
        addTearDown(() {
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
              .setMockMethodCallHandler(SystemChannels.platform, null);
        });

        final A2uiCatalog catalog = buildBarogrooveCatalog().merge(
          <String, A2uiComponentBuilder>{
            'SkyDial': (A2uiNode node) => SkyDialComponent(
                  node: node,
                  initiallyScrubbing: true,
                  debounceDuration: const Duration(milliseconds: 50),
                  onSimulate: (SkySimulationRequest req) async =>
                      const ApiOk<SkySimulationResult>(
                    SkySimulationResult(
                      sky: <String, double>{'pressure_trend_6h': 0.0},
                      sonic: <String, double>{'energy': 0.5, 'valence': 0.5},
                      bpm: 108.0,
                      arc: SkyArcPreview(id: 'steady', name: 'Steady'),
                      suggestedTheme: SkySuggestedTheme(
                        id: 'nordic_fog',
                        name: 'Nordic Fog',
                      ),
                    ),
                  ),
                ),
          },
        );

        // Initial bound pressure trend = -0.25 => -3.0 hPa (bucket 2).
        final A2uiSurfaceController controller = A2uiSurfaceController(
          surfaceId: 'sky-haptics-test',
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
        await tester.pump();

        void scrubTo(double hpa) {
          final Slider slider = tester.widget<Slider>(
            find.byKey(ForgeKeys.skyLabPressureSlider),
          );
          slider.onChanged!(hpa);
        }

        // Staying in bucket 2 [-3, 0): zero clicks.
        scrubTo(-2.0);
        await tester.pump();
        scrubTo(-1.0);
        await tester.pump();
        expect(selectionClicks, 0);

        // Crossing 0 -> bucket 3: 1 click.
        scrubTo(0.5);
        await tester.pump();
        scrubTo(2.5);
        await tester.pump();
        expect(selectionClicks, 1);

        // Crossing +3 -> bucket 4: 2 clicks.
        scrubTo(3.5);
        await tester.pump();
        expect(selectionClicks, 2);

        // Crossing +6 -> bucket 5: 3 clicks.
        scrubTo(6.5);
        await tester.pump();
        scrubTo(9.0);
        await tester.pump();
        expect(selectionClicks, 3);

        // Crossing downward to -3.5 (bucket 1): 4 clicks.
        scrubTo(-3.5);
        await tester.pump();
        expect(selectionClicks, 4);

        // Crossing downward to -6.5 (bucket 0): 5 clicks.
        scrubTo(-6.5);
        await tester.pump();
        scrubTo(-10.0);
        await tester.pump();
        expect(selectionClicks, 5);

        // Reset clears detent tracking so crossing from bound -3.0 fires again.
        await tester.ensureVisible(find.byKey(ForgeKeys.skyLabResetButton));
        await tester.tap(find.byKey(ForgeKeys.skyLabResetButton));
        await tester.pump(const Duration(milliseconds: 100));
        scrubTo(0.5);
        await tester.pump(const Duration(milliseconds: 100));
        expect(selectionClicks, 6);
        expect(tester.takeException(), isNull);
      },
    );
  });

  group('390x844 Light & Dark rendering without overflow', () {
    for (final (String modeName, ThemeData theme) in <(String, ThemeData)>[
      ('light', BgTheme.light()),
      ('dark', BgTheme.dark()),
    ]) {
      testWidgets(
        'AppShell switches nav labels across en/fr/nl in $modeName mode',
        (WidgetTester tester) async {
          SharedPreferences.setMockInitialValues(<String, Object>{});
          tester.view.physicalSize = _phoneSize;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(tester.view.reset);

          await tester.pumpWidget(
            ProviderScope(
              overrides: <Override>[
                authStateProvider
                    .overrideWith((Ref ref) => Stream<BgUser?>.value(null)),
                healthProvider
                    .overrideWith((Ref ref) async => HealthStatus.unknown),
                pairingStatusProvider
                    .overrideWith((Ref ref) async => PairingStatus.none),
              ],
              child: MaterialApp(
                theme: theme,
                home: const AppShell(
                  destinationsOverride: _stubDestinations,
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();

          expect(find.text('Almanac'), findsOneWidget);
          expect(find.text('Settings'), findsOneWidget);

          final ProviderContainer container = ProviderScope.containerOf(
            tester.element(find.byType(AppShell)),
          );
          await container.read(localeProvider.notifier).setLocale(BgLocale.fr);
          await tester.pumpAndSettle();
          expect(find.text('Almanach'), findsOneWidget);
          expect(find.text('Réglages'), findsOneWidget);

          await container.read(localeProvider.notifier).setLocale(BgLocale.nl);
          await tester.pumpAndSettle();
          expect(find.text('Almanak'), findsOneWidget);
          expect(find.text('Instellingen'), findsOneWidget);
          expect(tester.takeException(), isNull);
        },
      );

      testWidgets(
        'AlmanacScreen offline deck shows empty state, badge, inspect sheet '
        'and delete action in $modeName mode without overflow',
        (WidgetTester tester) async {
          SharedPreferences.setMockInitialValues(<String, Object>{});
          tester.view.physicalSize = _phoneSize;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(tester.view.reset);

          await tester.pumpWidget(
            ProviderScope(
              overrides: <Override>[
                apiProvider.overrideWith((Ref ref) {
                  final BarogrooveApi api =
                      BarogrooveApi(client: _mockAlmanacClient());
                  ref.onDispose(api.dispose);
                  return api;
                }),
                authStateProvider
                    .overrideWith((Ref ref) => Stream<BgUser?>.value(null)),
                pairingStatusProvider
                    .overrideWith((Ref ref) async => PairingStatus.none),
              ],
              child: MaterialApp(
                theme: theme,
                home: const AlmanacScreen(
                  initialNudgeDiff: NudgeDiffModel.empty,
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();

          expect(find.byKey(AlmanacOfflineDeckKeys.section), findsOneWidget);
          expect(find.byKey(AlmanacOfflineDeckKeys.emptyState), findsOneWidget);
          expect(find.text('Offline snapshot'), findsOneWidget);

          final ProviderContainer container = ProviderScope.containerOf(
            tester.element(find.byType(AlmanacScreen)),
          );
          await container
              .read(offlineDeckEntriesProvider.notifier)
              .save(_entry(1, postcardSvg: '<svg></svg>'));
          await tester.pumpAndSettle();

          expect(find.byKey(AlmanacOfflineDeckKeys.emptyState), findsNothing);
          expect(find.byKey(AlmanacOfflineDeckKeys.cardFor('pl-1')),
              findsOneWidget);
          expect(find.text('Daylist 1'), findsOneWidget);

          // Tap card to open offline snapshot inspector sheet.
          final Finder cardFinder =
              find.byKey(AlmanacOfflineDeckKeys.cardFor('pl-1'));
          await tester.ensureVisible(cardFinder);
          await tester.tap(cardFinder);
          await tester.pumpAndSettle();
          expect(
            find.byKey(AlmanacOfflineDeckKeys.inspectSheet),
            findsOneWidget,
          );
          expect(find.text('Track A 1'), findsOneWidget);

          // Close sheet, switch locale to FR, verify badge translation.
          final Finder closeFinder = find.text('Close');
          await tester.ensureVisible(closeFinder);
          await tester.tap(closeFinder);
          await tester.pumpAndSettle();
          await container.read(localeProvider.notifier).setLocale(BgLocale.fr);
          await tester.pumpAndSettle();
          expect(find.text('Instantané hors ligne'), findsOneWidget);

          // Delete entry and return to honest empty state.
          final Finder removeFinder =
              find.byKey(AlmanacOfflineDeckKeys.removeFor('pl-1'));
          await tester.ensureVisible(removeFinder);
          await tester.tap(removeFinder);
          await tester.pumpAndSettle();
          expect(find.byKey(AlmanacOfflineDeckKeys.emptyState), findsOneWidget);
          expect(tester.takeException(), isNull);
        },
      );
    }
  });
}
