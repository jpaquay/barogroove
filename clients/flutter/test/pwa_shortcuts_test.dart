import 'package:barogroove/api/models.dart';
import 'package:barogroove/app_theme.dart';
import 'package:barogroove/auth/auth_service.dart';
import 'package:barogroove/providers.dart';
import 'package:barogroove/screens/shell.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

const List<Widget> _stubDestinations = <Widget>[
  Center(key: ValueKey<String>('stub-forge'), child: Text('Stub Forge')),
  Center(key: ValueKey<String>('stub-set'), child: Text('Stub Set')),
  Center(key: ValueKey<String>('stub-almanac'), child: Text('Stub Almanac')),
  Center(key: ValueKey<String>('stub-dataviz'), child: Text('Stub DataViz')),
  Center(key: ValueKey<String>('stub-settings'), child: Text('Stub Settings')),
];

Future<void> _pumpShell(
  WidgetTester tester, {
  required Uri initialUri,
  Size size = const Size(390, 844),
}) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);

  await tester.pumpWidget(
    ProviderScope(
      overrides: <Override>[
        authStateProvider.overrideWith((Ref ref) => Stream<BgUser?>.value(null)),
        healthProvider.overrideWith(
          (Ref ref) async => const HealthStatus(
            status: 'ok',
            capabilities: <String, bool>{},
            degraded: <String>[],
          ),
        ),
        pairingStatusProvider.overrideWith(
          (Ref ref) async => PairingStatus.none,
        ),
      ],
      child: MaterialApp(
        theme: BgTheme.light(),
        home: AppShell(
          initialUri: initialUri,
          destinationsOverride: _stubDestinations,
        ),
      ),
    ),
  );
  await tester.pump();
}

void main() {
  group('PWA shortcut ?screen= resolver', () {
    test('maps manifest.json shortcuts and aliases to matching destinations', () {
      expect(
        destinationFromUri(Uri.parse('https://bg.netdev.be/?screen=forge')),
        BgDestination.forge,
      );
      expect(
        destinationFromUri(Uri.parse('https://bg.netdev.be/?screen=almanac')),
        BgDestination.almanac,
      );
      expect(
        destinationFromUri(Uri.parse('https://bg.netdev.be/?screen=dataviz')),
        BgDestination.dataViz,
      );
      expect(
        destinationFromUri(Uri.parse('https://bg.netdev.be/?screen=data-viz')),
        BgDestination.dataViz,
      );
      expect(
        destinationFromUri(Uri.parse('https://bg.netdev.be/?screen=set')),
        BgDestination.playlist,
      );
      expect(
        destinationFromUri(Uri.parse('https://bg.netdev.be/?screen=settings')),
        BgDestination.settings,
      );
    });

    test('normalizes case/whitespace and sanitizes unknown values to forge', () {
      expect(resolveScreenDestination(' ALMANAC '), BgDestination.almanac);
      expect(resolveScreenDestination('DataViz'), BgDestination.dataViz);
      expect(resolveScreenDestination(null), BgDestination.forge);
      expect(resolveScreenDestination(''), BgDestination.forge);
      expect(resolveScreenDestination('unknown_tab'), BgDestination.forge);
      expect(
        destinationFromUri(
          Uri.parse('https://bg.netdev.be/?screen=%3Cscript%3Ealert(1)%3C/script%3E'),
        ),
        BgDestination.forge,
      );
      expect(
        destinationFromUri(Uri.parse('https://bg.netdev.be/')),
        BgDestination.forge,
      );
    });
  });

  group('AppShell initial boot routing from ?screen=', () {
    testWidgets('boots directly to Almanac when /?screen=almanac is passed',
        (WidgetTester tester) async {
      await _pumpShell(
        tester,
        initialUri: Uri.parse('https://bg.netdev.be/?screen=almanac'),
      );

      final IndexedStack stack =
          tester.widget<IndexedStack>(find.byType(IndexedStack));
      final NavigationBar nav =
          tester.widget<NavigationBar>(find.byType(NavigationBar));
      expect(stack.index, BgDestination.almanac.index);
      expect(nav.selectedIndex, BgDestination.almanac.index);
      expect(tester.takeException(), isNull);
    });

    testWidgets('boots directly to Data Viz when /?screen=dataviz is passed',
        (WidgetTester tester) async {
      await _pumpShell(
        tester,
        initialUri: Uri.parse('https://bg.netdev.be/?screen=dataviz'),
      );

      final IndexedStack stack =
          tester.widget<IndexedStack>(find.byType(IndexedStack));
      final NavigationBar nav =
          tester.widget<NavigationBar>(find.byType(NavigationBar));
      expect(stack.index, BgDestination.dataViz.index);
      expect(nav.selectedIndex, BgDestination.dataViz.index);
      expect(tester.takeException(), isNull);
    });

    testWidgets('sanitizes unknown ?screen= value to Forge on boot',
        (WidgetTester tester) async {
      await _pumpShell(
        tester,
        initialUri: Uri.parse('https://bg.netdev.be/?screen=nonexistent'),
      );

      final IndexedStack stack =
          tester.widget<IndexedStack>(find.byType(IndexedStack));
      final NavigationBar nav =
          tester.widget<NavigationBar>(find.byType(NavigationBar));
      expect(stack.index, BgDestination.forge.index);
      expect(nav.selectedIndex, BgDestination.forge.index);
      expect(tester.takeException(), isNull);
    });
  });
}
