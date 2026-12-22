/// 1-Tap SVG Barograph Postcard Share/Export Modal.
///
/// Fetches a zero-dependency 1200x630 SVG Barograph Postcard from either:
///   * `GET /api/forge/{playlist_id}/postcard.svg` (when [playlistId] is set)
///   * `POST /api/lab/postcard.svg` (when [simulationRequest] is set)
///
/// Renders a crisp 1200:630 barograph preview inside a [RepaintBoundary] +
/// [CustomPaint], offers >= 48x48dp Copy SVG and Download SVG actions with
/// explicit [Semantics] labels, and preserves strict light/dark contrast.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../api/client.dart';
import '../../app_theme.dart';
import 'console/sky_lab_api.dart';

/// Opens the SVG Barograph Postcard share modal as a bottom sheet.
Future<void> showPostcardShareSheet(
  BuildContext context, {
  String? playlistId,
  SkySimulationRequest? simulationRequest,
  String? title,
  SkyLabApi? api,
  Future<ApiResult<String>> Function()? fetchSvg,
  Future<void> Function(String svg)? onCopySvg,
  Future<void> Function(String svg, String filename)? onDownloadSvg,
}) {
  return showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    shape: const RoundedRectangleBorder(borderRadius: BgSpace.brSheet),
    builder: (BuildContext sheetContext) => PostcardShareSheet(
      playlistId: playlistId,
      simulationRequest: simulationRequest,
      title: title,
      api: api,
      fetchSvg: fetchSvg,
      onCopySvg: onCopySvg,
      onDownloadSvg: onDownloadSvg,
    ),
  );
}

class PostcardShareSheet extends StatefulWidget {
  const PostcardShareSheet({
    this.playlistId,
    this.simulationRequest,
    this.title,
    this.api,
    this.fetchSvg,
    this.onCopySvg,
    this.onDownloadSvg,
    super.key,
  });

  static const Key sheetKey = Key('postcard.share.sheet');
  static const Key previewKey = Key('postcard.share.preview');
  static const Key copyButtonKey = Key('postcard.share.copy');
  static const Key downloadButtonKey = Key('postcard.share.download');
  static const Key retryButtonKey = Key('postcard.share.retry');
  static const Key closeButtonKey = Key('postcard.share.close');
  static const Key statusBannerKey = Key('postcard.share.status');

  final String? playlistId;
  final SkySimulationRequest? simulationRequest;
  final String? title;
  final SkyLabApi? api;

  /// Optional override for deterministic offline testing.
  final Future<ApiResult<String>> Function()? fetchSvg;

  /// Optional clipboard hook for deterministic testing.
  final Future<void> Function(String svg)? onCopySvg;

  /// Optional download hook for deterministic testing.
  final Future<void> Function(String svg, String filename)? onDownloadSvg;

  @override
  State<PostcardShareSheet> createState() => _PostcardShareSheetState();
}

class _PostcardShareSheetState extends State<PostcardShareSheet> {
  bool _loading = true;
  String? _svg;
  String? _error;
  String? _statusMessage;

  @override
  void initState() {
    super.initState();
    unawaited(_loadSvg());
  }

  String get _filename {
    final String? id = widget.playlistId?.trim();
    if (id != null && id.isNotEmpty) {
      final String clean = id.replaceAll(RegExp(r'[^a-zA-Z0-9_-]'), '_');
      return 'barogroove-$clean-postcard.svg';
    }
    return 'barogroove-sky-lab-postcard.svg';
  }

  Future<void> _loadSvg() async {
    setState(() {
      _loading = true;
      _error = null;
      _statusMessage = null;
    });

    final ApiResult<String> result;
    if (widget.fetchSvg != null) {
      result = await widget.fetchSvg!();
    } else {
      final SkyLabApi client = widget.api ?? SkyLabApi.shared;
      final String? playlistId = widget.playlistId?.trim();
      if (playlistId != null && playlistId.isNotEmpty) {
        result = await client.fetchForgePostcardSvg(playlistId);
      } else {
        result = await client.createLabPostcardSvg(
          widget.simulationRequest ?? const SkySimulationRequest(),
        );
      }
    }

    if (!mounted) return;
    result.when(
      ok: (String svg) {
        setState(() {
          _svg = svg;
          _loading = false;
          _error = null;
        });
      },
      failed: (ApiFailure<String> failure) {
        setState(() {
          _svg = null;
          _loading = false;
          _error = failure.message;
        });
      },
    );
  }

  Future<void> _copySvg() async {
    final String? svg = _svg;
    if (svg == null) return;
    try {
      if (widget.onCopySvg != null) {
        await widget.onCopySvg!(svg);
      } else {
        await Clipboard.setData(ClipboardData(text: svg));
      }
      if (!mounted) return;
      setState(() => _statusMessage = 'SVG copied to clipboard.');
    } catch (_) {
      if (!mounted) return;
      setState(() => _statusMessage = 'Could not access clipboard.');
    }
  }

  Future<void> _downloadSvg() async {
    final String? svg = _svg;
    if (svg == null) return;
    try {
      if (widget.onDownloadSvg != null) {
        await widget.onDownloadSvg!(svg, _filename);
        if (!mounted) return;
        setState(() => _statusMessage = 'Downloaded $_filename.');
        return;
      }
      final String encoded = base64Encode(utf8.encode(svg));
      final Uri dataUri = Uri.parse('data:image/svg+xml;base64,$encoded');
      final bool launched = await launchUrl(
        dataUri,
        mode: LaunchMode.externalApplication,
      );
      if (!mounted) return;
      if (launched) {
        setState(() => _statusMessage = 'Opened $_filename for download.');
      } else {
        await Clipboard.setData(ClipboardData(text: svg));
        if (!mounted) return;
        setState(
          () => _statusMessage =
              'Direct download unavailable; SVG copied to clipboard.',
        );
      }
    } catch (_) {
      if (!mounted) return;
      setState(() => _statusMessage = 'Could not export SVG file.');
    }
  }

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final bool isDark = Theme.of(context).brightness == Brightness.dark;
    final _ParsedPostcard? parsed =
        _svg == null ? null : _ParsedPostcard.parse(_svg!);
    final String sourceLabel = widget.playlistId != null
        ? 'Playlist ${widget.playlistId}'
        : 'What-If Sky Lab';

    return Semantics(
      container: true,
      label: 'Barograph SVG postcard share sheet',
      child: Container(
        key: PostcardShareSheet.sheetKey,
        color: colors.surface,
        padding: EdgeInsets.fromLTRB(
          BgSpace.lg,
          BgSpace.md,
          BgSpace.lg,
          BgSpace.xl + MediaQuery.viewInsetsOf(context).bottom,
        ),
        child: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Center(
                child: Container(
                  width: 36,
                  height: 4,
                  decoration: BoxDecoration(
                    color: colors.outlineVariant,
                    borderRadius: BgSpace.brSm,
                  ),
                ),
              ),
              const SizedBox(height: BgSpace.md),
              Row(
                children: <Widget>[
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      mainAxisSize: MainAxisSize.min,
                      children: <Widget>[
                        Semantics(
                          header: true,
                          child: Text(
                            widget.title ?? 'BAROGRAPH POSTCARD',
                            style: text.titleMedium?.copyWith(
                              color: colors.onSurface,
                            ),
                          ),
                        ),
                        const SizedBox(height: BgSpace.xxs),
                        Text(
                          '$sourceLabel · 1200 × 630 SVG',
                          style: text.bodySmall?.copyWith(
                            color: colors.onSurfaceVariant,
                          ),
                        ),
                      ],
                    ),
                  ),
                  Semantics(
                    button: true,
                    label: 'Close postcard share sheet',
                    child: IconButton(
                      key: PostcardShareSheet.closeButtonKey,
                      onPressed: () => Navigator.of(context).maybePop(),
                      constraints: const BoxConstraints(
                        minWidth: 48,
                        minHeight: 48,
                      ),
                      icon: Icon(
                        Icons.close_rounded,
                        size: BgIcon.chrome,
                        color: colors.onSurface,
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: BgSpace.lg),
              if (_loading)
                _buildLoading(colors, text)
              else if (_error != null)
                _buildError(colors, text)
              else if (_svg != null && parsed != null)
                _buildPreview(colors, text, isDark, parsed, _svg!),
              if (_statusMessage != null) ...<Widget>[
                const SizedBox(height: BgSpace.md),
                Semantics(
                  liveRegion: true,
                  child: Container(
                    key: PostcardShareSheet.statusBannerKey,
                    padding: const EdgeInsets.symmetric(
                      horizontal: BgSpace.md,
                      vertical: BgSpace.sm,
                    ),
                    decoration: BoxDecoration(
                      color: colors.surfaceContainerLow,
                      borderRadius: BgSpace.brSm,
                      border: Border.all(color: colors.outlineVariant),
                    ),
                    child: Text(
                      _statusMessage!,
                      style: text.bodySmall?.copyWith(color: colors.onSurface),
                    ),
                  ),
                ),
              ],
              const SizedBox(height: BgSpace.lg),
              Row(
                children: <Widget>[
                  Expanded(
                    child: Semantics(
                      button: true,
                      label: 'Copy SVG postcard markup to clipboard',
                      child: OutlinedButton.icon(
                        key: PostcardShareSheet.copyButtonKey,
                        onPressed: _svg == null ? null : _copySvg,
                        style: OutlinedButton.styleFrom(
                          minimumSize: const Size(48, 48),
                          padding: const EdgeInsets.symmetric(
                            horizontal: BgSpace.md,
                          ),
                        ),
                        icon: const Icon(
                          Icons.copy_rounded,
                          size: BgIcon.inline,
                        ),
                        label: const Text(
                          'Copy SVG',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(width: BgSpace.md),
                  Expanded(
                    child: Semantics(
                      button: true,
                      label: 'Download SVG barograph postcard',
                      child: FilledButton.icon(
                        key: PostcardShareSheet.downloadButtonKey,
                        onPressed: _svg == null ? null : _downloadSvg,
                        style: FilledButton.styleFrom(
                          minimumSize: const Size(48, 48),
                          padding: const EdgeInsets.symmetric(
                            horizontal: BgSpace.md,
                          ),
                        ),
                        icon: const Icon(
                          Icons.download_rounded,
                          size: BgIcon.inline,
                        ),
                        label: const Text(
                          'Download SVG',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildLoading(ColorScheme colors, TextTheme text) {
    return Container(
      height: 168,
      alignment: Alignment.center,
      decoration: BoxDecoration(
        color: colors.surfaceContainerLow,
        borderRadius: BgSpace.br,
        border: Border.all(color: colors.outlineVariant),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          SizedBox(
            width: 24,
            height: 24,
            child: CircularProgressIndicator(
              strokeWidth: 2,
              color: colors.primary,
            ),
          ),
          const SizedBox(height: BgSpace.sm),
          Text(
            'Rendering 1200×630 barograph postcard…',
            style: text.bodySmall?.copyWith(color: colors.onSurfaceVariant),
          ),
        ],
      ),
    );
  }

  Widget _buildError(ColorScheme colors, TextTheme text) {
    return Semantics(
      liveRegion: true,
      child: Container(
        padding: const EdgeInsets.all(BgSpace.lg),
        decoration: BoxDecoration(
          color: colors.surfaceContainerLow,
          borderRadius: BgSpace.br,
          border: Border.all(color: colors.error),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Text(
              'Could not load barograph postcard',
              style: text.titleSmall?.copyWith(color: colors.error),
            ),
            const SizedBox(height: BgSpace.xs),
            Text(
              _error!,
              style: text.bodySmall?.copyWith(color: colors.onSurface),
            ),
            const SizedBox(height: BgSpace.md),
            Semantics(
              button: true,
              label: 'Retry fetching SVG barograph postcard',
              child: OutlinedButton.icon(
                key: PostcardShareSheet.retryButtonKey,
                onPressed: _loadSvg,
                style: OutlinedButton.styleFrom(
                  minimumSize: const Size(48, 48),
                ),
                icon: const Icon(Icons.refresh_rounded, size: BgIcon.inline),
                label: const Text('Retry'),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildPreview(
    ColorScheme colors,
    TextTheme text,
    bool isDark,
    _ParsedPostcard parsed,
    String svg,
  ) {
    final double kb = utf8.encode(svg).length / 1024.0;
    return Semantics(
      container: true,
      label: 'Barograph postcard preview: ${parsed.headline}',
      value: '1200 by 630 SVG, ${kb.toStringAsFixed(1)} kilobytes',
      child: Container(
        key: PostcardShareSheet.previewKey,
        decoration: BoxDecoration(
          color: isDark ? BgPalette.slate950 : BgPalette.slate900,
          borderRadius: BgSpace.br,
          border: Border.all(color: colors.outlineVariant),
        ),
        clipBehavior: Clip.antiAlias,
        child: AspectRatio(
          aspectRatio: 1200 / 630,
          child: Stack(
            fit: StackFit.expand,
            children: <Widget>[
              RepaintBoundary(
                child: CustomPaint(
                  isComplex: true,
                  painter: _PostcardBarographPainter(
                    curve: parsed.curve,
                    accent: isDark ? BgPalette.sky500 : BgPalette.sky200,
                    gridColor: BgPalette.slate700,
                  ),
                ),
              ),
              Padding(
                padding: const EdgeInsets.all(BgSpace.lg),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Row(
                      children: <Widget>[
                        Flexible(
                          child: Text(
                            'BAROGROOVE · SVG POSTCARD',
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: text.labelSmall?.copyWith(
                              color: BgPalette.sky200,
                            ),
                          ),
                        ),
                        const SizedBox(width: BgSpace.sm),
                        Text(
                          '${kb.toStringAsFixed(1)} KB',
                          style: text.labelSmall?.copyWith(
                            color: BgPalette.slate300,
                            fontFeatures: const <FontFeature>[
                              FontFeature.tabularFigures(),
                            ],
                          ),
                        ),
                      ],
                    ),
                    const Spacer(),
                    Text(
                      parsed.headline,
                      style: text.titleLarge?.copyWith(
                        color: BgPalette.white,
                      ),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                    ),
                    if (parsed.subtitle.isNotEmpty) ...<Widget>[
                      const SizedBox(height: BgSpace.xs),
                      Text(
                        parsed.subtitle,
                        style: text.bodySmall?.copyWith(
                          color: BgPalette.slate200,
                        ),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                    ],
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _ParsedPostcard {
  const _ParsedPostcard({
    required this.headline,
    required this.subtitle,
    required this.curve,
  });

  final String headline;
  final String subtitle;
  final List<Offset> curve;

  static _ParsedPostcard parse(String svg) {
    final Iterable<RegExpMatch> textMatches =
        RegExp(r'<text[^>]*>([^<]+)</text>', multiLine: true).allMatches(svg);
    final List<String> lines = <String>[
      for (final RegExpMatch m in textMatches)
        _unescapeXml((m.group(1) ?? '').trim()),
    ].where((String s) => s.isNotEmpty).toList();

    final String headline = lines.length >= 2
        ? lines[1]
        : (lines.isNotEmpty ? lines.first : 'Atmospheric Barograph Postcard');
    final String subtitle = lines.length >= 3 ? lines[2] : '1200 × 630 vector';

    final List<Offset> points = <Offset>[];
    final RegExpMatch? polyMatch =
        RegExp(r'<polyline[^>]*points="([^"]+)"').firstMatch(svg);
    if (polyMatch != null) {
      final String rawPts = polyMatch.group(1) ?? '';
      for (final String token in rawPts.trim().split(RegExp(r'\s+'))) {
        final List<String> parts = token.split(',');
        if (parts.length == 2) {
          final double? x = double.tryParse(parts[0]);
          final double? y = double.tryParse(parts[1]);
          if (x != null && y != null) {
            points.add(Offset(x, y));
          }
        }
      }
    }

    return _ParsedPostcard(
      headline: headline,
      subtitle: subtitle,
      curve: points,
    );
  }

  static String _unescapeXml(String input) => input
      .replaceAll('&amp;', '&')
      .replaceAll('&lt;', '<')
      .replaceAll('&gt;', '>')
      .replaceAll('&quot;', '"')
      .replaceAll('&#39;', "'");
}

class _PostcardBarographPainter extends CustomPainter {
  const _PostcardBarographPainter({
    required this.curve,
    required this.accent,
    required this.gridColor,
  });

  final List<Offset> curve;
  final Color accent;
  final Color gridColor;

  @override
  void paint(Canvas canvas, Size size) {
    final Paint gridPaint = Paint()
      ..color = gridColor.withValues(alpha: 0.45)
      ..strokeWidth = 1;

    for (int i = 1; i <= 3; i++) {
      final double y = size.height * (i / 4);
      canvas.drawLine(Offset(0, y), Offset(size.width, y), gridPaint);
    }

    final Path path = Path();
    if (curve.length >= 2) {
      double minX = curve.first.dx;
      double maxX = curve.first.dx;
      double minY = curve.first.dy;
      double maxY = curve.first.dy;
      for (final Offset pt in curve) {
        minX = math.min(minX, pt.dx);
        maxX = math.max(maxX, pt.dx);
        minY = math.min(minY, pt.dy);
        maxY = math.max(maxY, pt.dy);
      }
      final double spanX = math.max(maxX - minX, 1.0);
      final double spanY = math.max(maxY - minY, 1.0);
      for (int i = 0; i < curve.length; i++) {
        final double nx = (curve[i].dx - minX) / spanX;
        final double ny = (curve[i].dy - minY) / spanY;
        final double px = 16 + nx * (size.width - 32);
        final double py = size.height * 0.25 + ny * (size.height * 0.4);
        if (i == 0) {
          path.moveTo(px, py);
        } else {
          path.lineTo(px, py);
        }
      }
    } else {
      // Fallback smooth barograph wave if the SVG used a custom path.
      path.moveTo(16, size.height * 0.48);
      for (int i = 1; i <= 12; i++) {
        final double t = i / 12.0;
        final double x = 16 + t * (size.width - 32);
        final double y = size.height * (0.48 - 0.14 * math.sin(t * math.pi));
        path.lineTo(x, y);
      }
    }

    final Paint strokePaint = Paint()
      ..color = accent
      ..strokeWidth = 2.5
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;
    canvas.drawPath(path, strokePaint);
  }

  @override
  bool shouldRepaint(_PostcardBarographPainter old) =>
      old.curve != curve ||
      old.accent != accent ||
      old.gridColor != gridColor;
}
