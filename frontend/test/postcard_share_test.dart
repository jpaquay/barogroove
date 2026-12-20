/// Unit and widget tests for the 1-Tap SVG Barograph Postcard Share Sheet:
///   * POST /api/lab/postcard.svg and GET /api/forge/{playlist_id}/postcard.svg
///   * Preview rendering with RepaintBoundary + CustomPaint
///   * Copy SVG & Download SVG actions (>= 48x48dp touch targets + Semantics)
///   * Error handling + retry recovery + light/dark contrast rendering
library;

import 'package:barogroove/api/client.dart';
import 'package:barogroove/app_theme.dart';
import 'package:barogroove/screens/widgets/console/sky_lab_api.dart';
import 'package:barogroove/screens/widgets/postcard_share_sheet.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

const String _samplePostcardSvg = '''
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630" width="1200" height="630">
  <rect width="1200" height="630" fill="#0F172A"/>
  <text x="64" y="80">BAROGROOVE</text>
  <text x="64" y="160">Storm Front Over Brussels</text>
  <text x="64" y="210">114.5 BPM · Falling −5.6 hPa/6h</text>
  <polyline points="80,320 260,350 480,410 720,460 1100,520" stroke="#38BDF8" fill="none"/>
</svg>
''';

void main() {
  group('SkyLabApi postcard endpoints', () {
    test('POST /api/lab/postcard.svg returns SVG markup', () async {
      final MockClient mock = MockClient((http.Request req) async {
        expect(req.method, 'POST');
        expect(req.url.path, '/api/lab/postcard.svg');
        return http.Response(
          _samplePostcardSvg,
          200,
          headers: const <String, String>{
            'content-type': 'image/svg+xml; charset=utf-8',
          },
        );
      });

      final SkyLabApi api = SkyLabApi(client: mock);
      final ApiResult<String> res = await api.createLabPostcardSvg(
        const SkySimulationRequest(
          pressureTrend6h: -0.6,
          title: 'Storm Front Over Brussels',
        ),
      );

      expect(res.isOk, isTrue);
      expect(res.valueOrNull, contains('<svg'));
    });

    test('GET /api/forge/{playlist_id}/postcard.svg handles 403 and 200',
        () async {
      final MockClient mock = MockClient((http.Request req) async {
        if (req.url.path == '/api/forge/pl-private/postcard.svg') {
          return http.Response('Forbidden', 403);
        }
        expect(req.url.path, '/api/forge/pl-public-1/postcard.svg');
        return http.Response(
          _samplePostcardSvg,
          200,
          headers: const <String, String>{'content-type': 'image/svg+xml; charset=utf-8'},
        );
      });

      final SkyLabApi api = SkyLabApi(client: mock);

      final ApiResult<String> denied =
          await api.fetchForgePostcardSvg('pl-private');
      expect(denied.isOk, isFalse);
      expect(denied.failureOrNull?.kind, ApiFailureKind.unauthorized);

      final ApiResult<String> ok =
          await api.fetchForgePostcardSvg('pl-public-1');
      expect(ok.isOk, isTrue);
      expect(ok.valueOrNull, contains('Storm Front Over Brussels'));
    });
  });

  group('PostcardShareSheet widget', () {
    for (final ThemeData theme in <ThemeData>[
      BgTheme.light(),
      BgTheme.dark(),
    ]) {
      testWidgets(
        'renders preview, >= 48dp Copy/Download actions, and Semantics '
        'in ${theme.brightness.name} mode',
        (WidgetTester tester) async {
          await tester.binding.setSurfaceSize(const Size(430, 860));
          addTearDown(() => tester.binding.setSurfaceSize(null));

          String? copiedSvg;
          String? downloadedFilename;

          await tester.pumpWidget(
            MaterialApp(
              theme: theme,
              home: Scaffold(
                body: PostcardShareSheet(
                  playlistId: 'pl-public-1',
                  fetchSvg: () async => const ApiOk<String>(_samplePostcardSvg),
                  onCopySvg: (String svg) async {
                    copiedSvg = svg;
                  },
                  onDownloadSvg: (String svg, String filename) async {
                    downloadedFilename = filename;
                  },
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();

          expect(find.byKey(PostcardShareSheet.sheetKey), findsOneWidget);
          expect(find.byKey(PostcardShareSheet.previewKey), findsOneWidget);
          expect(find.text('Storm Front Over Brussels'), findsOneWidget);
          expect(find.text('114.5 BPM · Falling −5.6 hPa/6h'), findsOneWidget);

          // RepaintBoundary isolates the CustomPaint preview canvas.
          expect(
            find.ancestor(
              of: find.byType(CustomPaint),
              matching: find.byType(RepaintBoundary),
            ),
            findsWidgets,
          );

          // Touch targets meet >= 48x48dp.
          final Size copySize =
              tester.getSize(find.byKey(PostcardShareSheet.copyButtonKey));
          final Size downloadSize =
              tester.getSize(find.byKey(PostcardShareSheet.downloadButtonKey));
          final Size closeSize =
              tester.getSize(find.byKey(PostcardShareSheet.closeButtonKey));
          expect(copySize.height, greaterThanOrEqualTo(48));
          expect(downloadSize.height, greaterThanOrEqualTo(48));
          expect(closeSize.width, greaterThanOrEqualTo(48));
          expect(closeSize.height, greaterThanOrEqualTo(48));

          // Semantics labels are present.
          expect(
            find.bySemanticsLabel(
              RegExp('Copy SVG postcard markup to clipboard'),
            ),
            findsOneWidget,
          );
          expect(
            find.bySemanticsLabel(
              RegExp('Download SVG barograph postcard'),
            ),
            findsOneWidget,
          );

          // Copy SVG invokes callback and displays status banner.
          await tester.tap(find.byKey(PostcardShareSheet.copyButtonKey));
          await tester.pumpAndSettle();
          expect(copiedSvg, contains('<svg'));
          expect(find.text('SVG copied to clipboard.'), findsOneWidget);

          // Download SVG invokes callback with sanitised filename.
          await tester.tap(find.byKey(PostcardShareSheet.downloadButtonKey));
          await tester.pumpAndSettle();
          expect(downloadedFilename, 'barogroove-pl-public-1-postcard.svg');
          expect(
            find.text('Downloaded barogroove-pl-public-1-postcard.svg.'),
            findsOneWidget,
          );
          expect(tester.takeException(), isNull);
        },
      );
    }

    testWidgets('shows error banner on failure and recovers on Retry',
        (WidgetTester tester) async {
      int attempts = 0;

      await tester.pumpWidget(
        MaterialApp(
          theme: BgTheme.light(),
          home: Scaffold(
            body: PostcardShareSheet(
              fetchSvg: () async {
                attempts++;
                if (attempts == 1) {
                  return const ApiFailure<String>(
                    message: 'Request failed (HTTP 503).',
                    statusCode: 503,
                    kind: ApiFailureKind.server,
                  );
                }
                return const ApiOk<String>(_samplePostcardSvg);
              },
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Could not load barograph postcard'), findsOneWidget);
      expect(find.text('Request failed (HTTP 503).'), findsOneWidget);
      expect(find.byKey(PostcardShareSheet.retryButtonKey), findsOneWidget);

      await tester.tap(find.byKey(PostcardShareSheet.retryButtonKey));
      await tester.pumpAndSettle();

      expect(attempts, 2);
      expect(find.byKey(PostcardShareSheet.previewKey), findsOneWidget);
      expect(find.text('Storm Front Over Brussels'), findsOneWidget);
    });
  });
}
