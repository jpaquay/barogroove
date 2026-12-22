/// The catalog: type name -> Flutter widget builder.
///
/// ## The rule this file exists to enforce
///
/// BAROGROOVE's component catalog is DECLARED once, in Python, and served
/// from `GET /api/surfaces/catalog`. What lives here is not a second
/// declaration — it is the *binding*: for each type name the server may use,
/// which Flutter widget draws it. The schema, the property names, the
/// defaults and the semantics all come from the server. If you find yourself
/// inventing a property here that the server does not send, you are building
/// the UI twice. Stop.
///
/// The registry is also the security boundary A2UI is built around: the agent
/// can only name types that are in this map. An unknown type does not
/// execute anything; it renders a placeholder.
library;

import 'package:flutter/material.dart';

import '../app_theme.dart';
import 'actions.dart';
import 'components/almanac_timeline.dart';
import 'components/genre_corridor.dart';
import 'components/rationale_card.dart';
import 'components/sky_dial.dart';
import 'components/telemetry_inspector.dart';
import 'components/theme_chips.dart';
import 'components/track_list.dart';
import 'data_model.dart';
import 'messages.dart';

// ===========================================================================
// Host — what a component may ask of the surface it lives in
// ===========================================================================

/// The surface controller, as seen by a component builder.
///
/// Declared as an interface here (rather than importing the controller) so
/// that `components/` depends only on `catalog.dart` and the dependency graph
/// stays acyclic.
abstract interface class A2uiHost {
  String get surfaceId;

  SurfaceDataModel get dataModel;

  /// Builds a component by id, in the given scope. Used for children.
  /// Returns a placeholder if the id is unknown.
  Widget buildById(String id, ScopedDataModel scope, BuildContext context);

  /// Fires a declarative action back at the agent.
  void fireAction(
    A2uiAction action,
    ScopedDataModel scope, {
    String? componentId,
    BuildContext? context,
  });

  /// True while an action round trip is in flight. Components use it to
  /// disable affordances rather than letting the user double-fire.
  bool get busy;

  /// Client-side functions available to `FunctionCall` bindings.
  Object? callFunction(String name, List<Object?> args);
}

// ===========================================================================
// Node — the argument every component builder receives
// ===========================================================================

/// One component instance, bound to a data scope, ready to build.
///
/// All property access goes through here so that binding resolution,
/// null-handling and template scoping happen in exactly one place.
final class A2uiNode {
  const A2uiNode({
    required this.component,
    required this.scope,
    required this.host,
    required this.context,
  });

  final A2uiComponent component;
  final ScopedDataModel scope;
  final A2uiHost host;
  final BuildContext context;

  String get id => component.id;

  ThemeData get theme => Theme.of(context);
  ColorScheme get colors => Theme.of(context).colorScheme;
  TextTheme get text => Theme.of(context).textTheme;

  // --- Binding resolution ------------------------------------------------

  /// Resolves a [DynamicValue] to a concrete value.
  ///
  /// Literals pass through. Paths are read from the scoped data model.
  /// Function calls are evaluated against the host's function registry, with
  /// their own arguments resolved first.
  Object? resolveDynamic(DynamicValue? d) {
    if (d == null) return null;
    switch (d.kind) {
      case DynamicKind.literal:
        return d.literalValue;
      case DynamicKind.path:
        return scope.resolve(d.pointer!);
      case DynamicKind.functionCall:
        final FunctionCall call = d.call!;
        final List<Object?> args = <Object?>[
          for (final DynamicValue a in call.args) resolveDynamic(a),
        ];
        return host.callFunction(call.name, args);
    }
  }

  /// Resolves a named property.
  Object? value(String key) => resolveDynamic(component.dyn(key));

  String? string(String key) {
    final Object? v = value(key);
    if (v == null) return null;
    return v is String ? v : '$v';
  }

  /// Non-null string with a fallback, for properties that must render
  /// something. Empty strings count as absent.
  String stringOr(String key, String fallback) {
    final String? s = string(key);
    return (s == null || s.isEmpty) ? fallback : s;
  }

  double? number(String key) => asDoubleOrNull(value(key));

  double numberOr(String key, double fallback) => number(key) ?? fallback;

  bool boolean(String key, {bool fallback = false}) =>
      asBoolOrNull(value(key)) ?? fallback;

  List<Object?> list(String key) => asJsonList(value(key)) ?? const <Object?>[];

  JsonMap? map(String key) => asJsonMap(value(key));

  List<String> strings(String key) => asStringList(value(key));

  /// The pointer a property is bound to, if it is a path binding. Components
  /// that iterate a bound list (TrackList, AlmanacTimeline) need the pointer
  /// itself, not just the value, so they can scope their rows.
  String? boundPath(String key) {
    final DynamicValue? d = component.dyn(key);
    return d?.kind == DynamicKind.path ? d!.pointer : null;
  }

  /// Every data-model pointer this component reads. The renderer uses this to
  /// skip rebuilds for unrelated `updateDataModel` messages.
  Iterable<String> get dependencies sync* {
    for (final Object? raw in component.properties.values) {
      final DynamicValue? d = DynamicValue.parse(raw);
      if (d != null) yield* d.dependencies;
    }
    final ChildList children = component.children();
    if (children.isTemplate) yield children.templatePath!;
  }

  // --- Children ----------------------------------------------------------

  /// Builds the children named by [key], handling both ChildList forms.
  ///
  /// Explicit: each id is built once in the current scope.
  /// Template: the bound array is read, and the prototype component is built
  /// once per element with the scope rebased onto `<path>/<index>`. That
  /// rebasing is what lets the prototype say `title` and get the right row's
  /// title without the agent emitting one component per row.
  List<Widget> childrenOf([String key = 'children']) {
    final ChildList spec = component.children(key);

    if (!spec.isTemplate) {
      return <Widget>[
        for (final String childId in spec.ids)
          host.buildById(childId, scope, context),
      ];
    }

    final String path = spec.templatePath!;
    final String prototypeId = spec.templateComponentId!;
    final PointerLookup lookup = scope.resolveEntry(path);

    if (!lookup.found) {
      return <Widget>[
        A2uiPlaceholder.binding(
          componentId: component.id,
          detail: 'template list "$path" is not in the data model'
              '${lookup.missingSegment == null ? '' : ' '
                  '(missing "${lookup.missingSegment}")'}',
        ),
      ];
    }

    final List<Object?>? items = asJsonList(lookup.value);
    if (items == null) {
      return <Widget>[
        A2uiPlaceholder.binding(
          componentId: component.id,
          detail: 'template list "$path" is not an array',
        ),
      ];
    }
    if (items.isEmpty) return const <Widget>[];

    final String absoluteBase = scope.absolute(path);
    final ScopedDataModel listScope =
        ScopedDataModel(scope.model, JsonPointer.parse(absoluteBase));

    return <Widget>[
      for (var i = 0; i < items.length; i++)
        KeyedSubtree(
          key: ValueKey<String>('$prototypeId#$i'),
          child: host.buildById(prototypeId, listScope.index(i), context),
        ),
    ];
  }

  /// Builds a single child named by [key], e.g. `"child": "header"`.
  Widget? childOf(String key) {
    final String? childId = component.constString(key);
    if (childId == null) return null;
    return host.buildById(childId, scope, context);
  }

  // --- Actions -----------------------------------------------------------

  /// The action attached to this component under [key], if any.
  A2uiAction? action([String key = 'action']) =>
      A2uiAction.parse(component.properties[key]);

  /// A tap handler for [key], or `null` if the component declares no action
  /// (which correctly renders the affordance as disabled).
  VoidCallback? onTap([String key = 'action']) {
    final A2uiAction? a = action(key);
    if (a == null) return null;
    if (host.busy) return null;
    return () => host.fireAction(
          a,
          scope,
          componentId: component.id,
          context: context,
        );
  }

  /// Fires an action with extra payload resolved at the call site — used by
  /// components whose payload depends on gesture detail (a slider value, the
  /// index of the tapped row).
  void fire(A2uiAction action, {JsonMap extra = const <String, Object?>{}}) {
    host.fireAction(
      extra.isEmpty
          ? action
          : A2uiAction(
              actionId: action.actionId,
              payload: <String, DynamicValue>{
                ...action.payload,
                for (final MapEntry<String, Object?> e in extra.entries)
                  e.key: DynamicValue.literal(e.value),
              },
              confirm: action.confirm,
              sendDataModel: action.sendDataModel,
            ),
      scope,
      componentId: component.id,
      context: context,
    );
  }
}

// ===========================================================================
// Registry
// ===========================================================================

typedef A2uiComponentBuilder = Widget Function(A2uiNode node);

/// Immutable map of type name -> builder.
final class A2uiCatalog {
  const A2uiCatalog(this._builders);

  final Map<String, A2uiComponentBuilder> _builders;

  bool contains(String type) => _builders.containsKey(type);

  Iterable<String> get types => _builders.keys;

  A2uiComponentBuilder? builderFor(String type) => _builders[type];

  /// Returns a new catalog with [others] layered on top. Later wins, so a
  /// BAROGROOVE component may override a primitive of the same name.
  A2uiCatalog merge(Map<String, A2uiComponentBuilder> others) =>
      A2uiCatalog(<String, A2uiComponentBuilder>{..._builders, ...others});
}

// ===========================================================================
// Placeholder — the graceful-degradation surface
// ===========================================================================

/// What we render when something is wrong.
///
/// Visible, bounded, non-fatal and *specific*. A silent blank teaches nobody
/// anything; a red screen of death loses the rest of the page. This is a
/// small bordered note that names the problem and lets the surrounding UI
/// carry on.
class A2uiPlaceholder extends StatelessWidget {
  const A2uiPlaceholder({
    required this.title,
    required this.detail,
    this.severity = A2uiPlaceholderSeverity.warning,
    super.key,
  });

  /// An unrecognised component type.
  factory A2uiPlaceholder.unknownType({
    required String componentId,
    required String type,
    required Iterable<String> known,
  }) {
    final String label = type.isEmpty ? '(no type)' : type;
    return A2uiPlaceholder(
      title: 'Unsupported component "$label"',
      detail: 'Component "$componentId" asked for a type this build does not '
          'know. The server catalog and this client are out of step. '
          'Known types: ${(known.toList()..sort()).join(', ')}.',
    );
  }

  /// A binding that did not resolve.
  factory A2uiPlaceholder.binding({
    required String componentId,
    required String detail,
  }) =>
      A2uiPlaceholder(
        title: 'Missing data',
        detail: '"$componentId": $detail',
      );

  /// A message we could not parse at all.
  factory A2uiPlaceholder.message({required String reason}) =>
      A2uiPlaceholder(
        title: 'Malformed A2UI message',
        detail: reason,
        severity: A2uiPlaceholderSeverity.error,
      );

  /// Debug/test-only observation point for every degradation.
  ///
  /// The placeholder is deliberately non-fatal: a grey note beats a white
  /// screen for a user. But "non-fatal" had become "silent", and three
  /// separate binding regressions reached production as screenshots because
  /// nothing in CI could see this widget being built. This hook is how a test
  /// sees it.
  ///
  /// It fires from inside an [assert], so it is compiled out of release
  /// entirely and cannot change what a user gets. Do NOT promote it to a
  /// throw: a hard failure in front of a user is strictly worse than a note
  /// that names the problem.
  ///
  /// See `frontend/test/a2ui_surface_contract_test.dart`, which registers it
  /// and fails the build if any real surface payload trips it.
  static void Function(A2uiPlaceholder placeholder)? debugOnDegrade;

  final String title;
  final String detail;
  final A2uiPlaceholderSeverity severity;

  @override
  Widget build(BuildContext context) {
    assert(() {
      debugOnDegrade?.call(this);
      return true;
    }());

    final ColorScheme colors = Theme.of(context).colorScheme;
    final TextTheme text = Theme.of(context).textTheme;
    final Color tone = switch (severity) {
      A2uiPlaceholderSeverity.error => colors.error,
      A2uiPlaceholderSeverity.warning => BgPalette.warn,
    };

    // The accent bar is a clipped child, not a BorderSide.
    //
    // A BoxDecoration cannot combine a borderRadius with a Border whose sides
    // differ in colour -- Flutter throws "a borderRadius can only be given on
    // borders with uniform colors" at paint time. This widget is the
    // placeholder every degradation path renders, so that exception turned any
    // single unknown component into a crashed surface: the failure handler was
    // the thing that failed.
    //
    // Uniform outline on the decoration, coloured edge drawn inside a
    // ClipRRect, so the rounded corners and the accent both survive.
    return Semantics(
      liveRegion: true,
      child: Container(
        width: double.infinity,
        margin: const EdgeInsets.symmetric(vertical: BgSpace.sm),
        decoration: BoxDecoration(
          color: colors.surfaceContainerLow,
          borderRadius: BgSpace.brSm,
          border: Border.all(color: colors.outlineVariant),
        ),
        child: ClipRRect(
          borderRadius: BgSpace.brSm,
          child: IntrinsicHeight(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                SizedBox(width: 3, child: ColoredBox(color: tone)),
                Expanded(
                  child: Padding(
                    padding: const EdgeInsets.all(BgSpace.md),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      mainAxisSize: MainAxisSize.min,
                      children: <Widget>[
                        Text(
                          title,
                          style: text.titleSmall?.copyWith(color: tone),
                        ),
                        const SizedBox(height: BgSpace.xs),
                        Text(detail, style: text.bodySmall),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

enum A2uiPlaceholderSeverity { warning, error }

// ===========================================================================
// Primitives
// ===========================================================================

/// The layout and text primitives from the A2UI basic catalog.
///
/// BAROGROOVE's Python catalog composes its six domain components inside
/// these, so the client has to know them. They are deliberately plain: all
/// the visual identity lives in [BgTheme], not in per-component styling.
Map<String, A2uiComponentBuilder> basicComponents() =>
    <String, A2uiComponentBuilder>{
      'Text': (A2uiNode n) {
        final String content = n.stringOr('text', '');
        final String variant = n.component.constString('variant') ??
            n.component.constString('style') ??
            'body';
        final TextTheme t = n.text;
        final TextStyle? style = switch (variant) {
          'h1' || 'display' => t.displaySmall,
          'h2' => t.headlineMedium,
          'h3' => t.headlineSmall,
          'h4' || 'title' => t.titleLarge,
          'h5' => t.titleMedium,
          'h6' || 'subtitle' => t.titleSmall,
          'caption' => t.bodySmall,
          'eyebrow' || 'label' => t.labelSmall,
          _ => t.bodyMedium,
        };
        final Widget child = Text(
          variant == 'eyebrow' ? content.toUpperCase() : content,
          style: style,
          textAlign: switch (n.component.constString('align')) {
            'center' => TextAlign.center,
            'end' || 'right' => TextAlign.end,
            _ => TextAlign.start,
          },
        );
        return content.isEmpty ? const SizedBox.shrink() : child;
      },
      'Column': (A2uiNode n) {
        final String? heading = n.string('heading');
        final String? subheading = n.string('subheading');
        final double gap = switch (n.component.constString('gap')) {
          'section' || 'xl' => BgSpace.xl,
          'lg' => BgSpace.lg,
          'sm' => BgSpace.sm,
          _ => n.numberOr('gap', BgSpace.md),
        };
        return Column(
          crossAxisAlignment: _crossAxis(n.component.constString('align')),
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            if (heading != null && heading.isNotEmpty) ...<Widget>[
              Text(
                heading,
                style: n.text.titleLarge?.copyWith(fontWeight: FontWeight.w700),
              ),
              if (subheading != null && subheading.isNotEmpty) ...<Widget>[
                const SizedBox(height: 4),
                Text(
                  subheading,
                  style: n.text.bodyMedium?.copyWith(
                    color: n.colors.onSurfaceVariant,
                  ),
                ),
              ],
              const SizedBox(height: BgSpace.md),
            ],
            ..._spaced(
              n.childrenOf(),
              gap,
              Axis.vertical,
            ),
          ],
        );
      },
      'Row': (A2uiNode n) => Row(
            crossAxisAlignment: CrossAxisAlignment.center,
            mainAxisAlignment: _mainAxis(n.component.constString('justify')),
            children: _spaced(
              n.childrenOf(),
              n.numberOr('gap', BgSpace.md),
              Axis.horizontal,
            ),
          ),
      'Wrap': (A2uiNode n) => Wrap(
            spacing: n.numberOr('gap', BgSpace.sm),
            runSpacing: n.numberOr('runGap', BgSpace.sm),
            children: n.childrenOf(),
          ),
      'Card': (A2uiNode n) {
        final String? heading = n.string('title');
        return Card(
          child: Padding(
            padding: const EdgeInsets.all(BgSpace.lg),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                if (heading != null && heading.isNotEmpty) ...<Widget>[
                  Text(heading, style: n.text.titleMedium),
                  const SizedBox(height: BgSpace.md),
                ],
                ..._spaced(n.childrenOf(), BgSpace.md, Axis.vertical),
              ],
            ),
          ),
        );
      },
      'Divider': (A2uiNode _) => const Divider(height: BgSpace.xl),
      'Spacer': (A2uiNode n) =>
          SizedBox(height: n.numberOr('size', BgSpace.lg)),
      'Button': (A2uiNode n) {
        final String label = n.stringOr('label', n.stringOr('text', 'Continue'));
        final VoidCallback? onPressed = n.onTap();
        final String kind = n.component.constString('kind') ??
            n.component.constString('variant') ??
            'filled';
        return switch (kind) {
          'text' => TextButton(onPressed: onPressed, child: Text(label)),
          'outlined' =>
            OutlinedButton(onPressed: onPressed, child: Text(label)),
          _ => FilledButton(onPressed: onPressed, child: Text(label)),
        };
      },
      'Image': (A2uiNode n) {
        final String? url = n.string('url') ?? n.string('src');
        if (url == null || url.isEmpty) return const SizedBox.shrink();
        return ClipRRect(
          borderRadius: BgSpace.brSm,
          child: Image.network(
            url,
            fit: BoxFit.cover,
            // A dead image URL must not take the surface with it.
            errorBuilder: (_, __, ___) => Container(
              height: 96,
              color: n.colors.surfaceContainer,
              alignment: Alignment.center,
              child: Icon(Icons.image_not_supported_outlined,
                  color: n.colors.onSurfaceVariant),
            ),
          ),
        );
      },
      'List': (A2uiNode n) => Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            mainAxisSize: MainAxisSize.min,
            children: _spaced(
              n.childrenOf('children'),
              n.numberOr('gap', BgSpace.sm),
              Axis.vertical,
            ),
          ),
      'Badge': (A2uiNode n) {
        final String label = n.stringOr('label', '');
        if (label.isEmpty) return const SizedBox.shrink();
        return Container(
          padding: const EdgeInsets.symmetric(
              horizontal: BgSpace.sm, vertical: 2),
          decoration: BoxDecoration(
            color: n.colors.surfaceContainer,
            borderRadius: BgSpace.brSm,
            border: Border.all(color: n.colors.outlineVariant),
          ),
          child: Text(label, style: n.text.labelSmall),
        );
      },
      'Stack': _buildStack,
      'Notice': _buildNotice,
    };

CrossAxisAlignment _crossAxis(String? v) => switch (v) {
      'center' => CrossAxisAlignment.center,
      'end' => CrossAxisAlignment.end,
      'stretch' => CrossAxisAlignment.stretch,
      _ => CrossAxisAlignment.start,
    };

MainAxisAlignment _mainAxis(String? v) => switch (v) {
      'center' => MainAxisAlignment.center,
      'end' => MainAxisAlignment.end,
      'between' => MainAxisAlignment.spaceBetween,
      'around' => MainAxisAlignment.spaceAround,
      _ => MainAxisAlignment.start,
    };

List<Widget> _spaced(List<Widget> children, double gap, Axis axis) {
  if (children.length < 2 || gap <= 0) return children;
  final List<Widget> out = <Widget>[];
  for (var i = 0; i < children.length; i++) {
    out.add(children[i]);
    if (i != children.length - 1) {
      out.add(axis == Axis.vertical
          ? SizedBox(height: gap)
          : SizedBox(width: gap));
    }
  }
  return out;
}

const Set<String> _signedSkyDims = <String>{
  'pressure_trend_6h',
  'pressure_norm_deviation',
  'temp_norm_deviation',
  'daylight_delta',
};

double _spaceToken(A2uiNode n, String key, {required double fallback}) {
  final String? token = n.component.constString(key);
  return switch (token) {
    'none' => 0.0,
    'xs' => BgSpace.xs,
    'sm' => BgSpace.sm,
    'md' => BgSpace.md,
    'lg' => BgSpace.lg,
    'xl' || 'section' => BgSpace.xl,
    'xxl' => BgSpace.xxl,
    _ => n.numberOr(key, fallback),
  };
}

Widget _buildStack(A2uiNode n) {
  final String direction = n.component.constString('direction') ?? 'vertical';
  final double gap = _spaceToken(n, 'gap', fallback: BgSpace.md);
  final double pad = _spaceToken(n, 'padding', fallback: 0.0);
  final double? maxWidth = n.number('maxWidth');
  final String? heading = n.string('heading');
  final String? subheading = n.string('subheading');
  final List<Widget> children = n.childrenOf();

  final Widget content = direction == 'horizontal'
      ? Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: _spaced(children, gap, Axis.horizontal),
        )
      : Column(
          crossAxisAlignment: _crossAxis(n.component.constString('align')),
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            if (heading != null && heading.isNotEmpty) ...<Widget>[
              Text(
                heading,
                style: n.text.titleLarge?.copyWith(fontWeight: FontWeight.w700),
              ),
              if (subheading != null && subheading.isNotEmpty) ...<Widget>[
                const SizedBox(height: 4),
                Text(
                  subheading,
                  style: n.text.bodyMedium?.copyWith(
                    color: n.colors.onSurfaceVariant,
                  ),
                ),
              ],
              const SizedBox(height: BgSpace.md),
            ],
            ..._spaced(children, gap, Axis.vertical),
          ],
        );

  Widget result = pad > 0 ? Padding(padding: EdgeInsets.all(pad), child: content) : content;
  if (maxWidth != null && maxWidth > 0) {
    result = Align(
      alignment: Alignment.topCenter,
      child: ConstrainedBox(
        constraints: BoxConstraints(maxWidth: maxWidth),
        child: result,
      ),
    );
  }
  return result;
}

Widget _buildNotice(A2uiNode n) {
  final String toneKey = n.stringOr('tone', 'info');
  final Color accent = switch (toneKey) {
    'critical' || 'error' => n.colors.error,
    'warning' || 'warn' => BgPalette.warn,
    'positive' || 'ok' => BgPalette.ok,
    _ => n.colors.primary,
  };
  final String title = n.stringOr('title', 'Notice');
  final String message = n.stringOr('message', '');
  final String? detail = n.string('detail');
  final List<String> degraded = n.strings('degraded');
  final VoidCallback? onRetry = n.onTap('onRetry') ?? n.onTap('action');

  return Semantics(
    liveRegion: true,
    child: Container(
      width: double.infinity,
      decoration: BoxDecoration(
        color: n.colors.surfaceContainerLow,
        borderRadius: BgSpace.brSm,
        border: Border.all(color: n.colors.outlineVariant),
      ),
      child: ClipRRect(
        borderRadius: BgSpace.brSm,
        child: IntrinsicHeight(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: <Widget>[
              SizedBox(width: 3, child: ColoredBox(color: accent)),
              Expanded(
                child: Padding(
                  padding: const EdgeInsets.all(BgSpace.lg),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Text(
                        title,
                        style: n.text.titleMedium?.copyWith(
                          color: accent,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      if (message.isNotEmpty) ...<Widget>[
                        const SizedBox(height: BgSpace.xs),
                        Text(message, style: n.text.bodyMedium),
                      ],
                      if (detail != null && detail.isNotEmpty) ...<Widget>[
                        const SizedBox(height: BgSpace.xs),
                        Text(
                          detail,
                          style: n.text.bodySmall?.copyWith(
                            color: n.colors.onSurfaceVariant,
                          ),
                        ),
                      ],
                      if (degraded.isNotEmpty) ...<Widget>[
                        const SizedBox(height: BgSpace.sm),
                        for (final String note in degraded)
                          Text(
                            '• $note',
                            style: n.text.bodySmall?.copyWith(
                              color: n.colors.onSurfaceVariant,
                            ),
                          ),
                      ],
                      if (onRetry != null) ...<Widget>[
                        const SizedBox(height: BgSpace.md),
                        OutlinedButton(
                          onPressed: onRetry,
                          child: const Text('Retry'),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    ),
  );
}

Widget _buildSkyDial(A2uiNode n) {
  if (n.map('vector') != null || n.map('sky') != null) {
    return SkyDialComponent(node: n);
  }
  final bool hasRawShape = n.component.properties.containsKey('heroDimension') ||
      n.component.properties.containsKey('spokes');
  if (!hasRawShape) {
    return SkyDialComponent(node: n);
  }

  final ChildList spokes = n.component.children('spokes');
  final String dimsPath =
      spokes.isTemplate ? spokes.templatePath! : '/sky/dimensions';
  final List<Object?> dims =
      asJsonList(n.scope.resolve(dimsPath)) ?? const <Object?>[];

  final JsonMap vector = <String, Object?>{
    'stale': n.boolean('stale'),
    'notes': n.strings('notes'),
  };
  final String? observedAt = n.string('observedAt') ?? n.string('observed_at');
  if (observedAt != null && observedAt.isNotEmpty) {
    vector['observed_at'] = observedAt;
  }
  for (final Object? rawDim in dims) {
    final JsonMap? d = asJsonMap(rawDim);
    if (d == null) continue;
    final String? dimId = asStringOrNull(d['dimensionId']);
    if (dimId == null || dimId.isEmpty) continue;
    final Object? rawVal = _signedSkyDims.contains(dimId)
        ? (d['signed'] ?? d['value'])
        : (d['value'] ?? d['signed']);
    vector[dimId] = asDoubleOrNull(rawVal) ?? 0.0;
  }

  final String title = n.string('title') ??
      n.string('heroLabel') ??
      asStringOrNull(n.scope.resolve('/sky/heading')) ??
      'SKY READING';

  final A2uiComponent adapted = A2uiComponent(
    id: n.component.id,
    type: n.component.type,
    properties: <String, Object?>{
      ...n.component.properties,
      'vector': vector,
      'title': title,
    },
    raw: n.component.raw,
  );
  return SkyDialComponent(
    node: A2uiNode(
      component: adapted,
      scope: n.scope,
      host: n.host,
      context: n.context,
    ),
  );
}

Widget _buildSkyDialSpoke(A2uiNode n) {
  final String label = n.stringOr('label', n.stringOr('dimensionId', 'Dimension'));
  final double rawVal = n.number('signed') ?? n.number('value') ?? 0.0;
  final String unit = n.stringOr('unit', '');
  final String display = n.stringOr(
    'display',
    unit.isEmpty ? rawVal.toStringAsFixed(2) : '${rawVal.toStringAsFixed(2)} $unit',
  );
  final String tier = n.stringOr('tier', 'derivative');
  final double progress = (n.number('value') ?? rawVal.abs()).clamp(0.0, 1.0);
  final VoidCallback? onTap = n.onTap('onTap') ?? n.onTap('action');

  return InkWell(
    onTap: onTap,
    borderRadius: BgSpace.brSm,
    child: Padding(
      padding: const EdgeInsets.symmetric(
        horizontal: BgSpace.md,
        vertical: BgSpace.sm,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Row(
            children: <Widget>[
              Expanded(
                child: Text(
                  label,
                  style: tier == 'state'
                      ? n.text.bodySmall?.copyWith(color: n.colors.onSurfaceVariant)
                      : n.text.bodyMedium,
                ),
              ),
              Text(
                display,
                style: n.text.labelMedium?.copyWith(fontWeight: FontWeight.w600),
              ),
            ],
          ),
          const SizedBox(height: BgSpace.xs),
          ClipRRect(
            borderRadius: BgSpace.brSm,
            child: LinearProgressIndicator(
              value: progress,
              minHeight: tier == 'hero' ? 6 : 4,
              backgroundColor: n.colors.surfaceContainerHighest,
              valueColor: AlwaysStoppedAnimation<Color>(
                tier == 'state' ? n.colors.onSurfaceVariant : n.colors.primary,
              ),
            ),
          ),
        ],
      ),
    ),
  );
}

Widget _buildThemeChip(A2uiNode n) {
  final String name = n.stringOr('name', n.stringOr('themeId', 'Theme'));
  final String? tagline = n.string('tagline');
  final String? iconToken = n.string('icon');
  final bool selected = n.boolean('selected');
  final String? swatchHex = n.string('swatchAccent');
  final Color accent = swatchHex != null
      ? BgTheme.parseHex(swatchHex, fallback: n.colors.primary)
      : n.colors.primary;
  final VoidCallback? onSelect = n.onTap('onSelect') ?? n.onTap('action');

  return Material(
    color: selected ? accent.withValues(alpha: 0.12) : n.colors.surface,
    borderRadius: BgSpace.brSm,
    child: InkWell(
      onTap: onSelect,
      borderRadius: BgSpace.brSm,
      child: Container(
        padding: const EdgeInsets.all(BgSpace.md),
        decoration: BoxDecoration(
          borderRadius: BgSpace.brSm,
          border: Border.all(
            color: selected ? accent : n.colors.outlineVariant,
            width: selected ? 1.5 : 1,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Icon(themeIconForToken(iconToken), size: 18, color: accent),
            const SizedBox(width: BgSpace.sm),
            Flexible(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  Text(
                    name,
                    style: n.text.titleSmall?.copyWith(
                      fontWeight: selected ? FontWeight.w700 : FontWeight.w600,
                    ),
                  ),
                  if (tagline != null && tagline.isNotEmpty)
                    Text(
                      tagline,
                      style: n.text.bodySmall?.copyWith(
                        color: n.colors.onSurfaceVariant,
                      ),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                    ),
                ],
              ),
            ),
          ],
        ),
      ),
    ),
  );
}

Widget _buildGenreOption(A2uiNode n) {
  final String name = n.stringOr('name', n.stringOr('genreId', 'Genre'));
  final String? description = n.string('description');
  final List<String> tags = n.strings('tags');
  final bool selected = n.boolean('selected');
  final VoidCallback? onSelect = n.onTap('onSelect') ?? n.onTap('action');

  return Material(
    color: selected
        ? n.colors.primaryContainer.withValues(alpha: 0.35)
        : n.colors.surface,
    borderRadius: BgSpace.brSm,
    child: InkWell(
      onTap: onSelect,
      borderRadius: BgSpace.brSm,
      child: Container(
        padding: const EdgeInsets.all(BgSpace.md),
        decoration: BoxDecoration(
          borderRadius: BgSpace.brSm,
          border: Border.all(
            color: selected ? n.colors.primary : n.colors.outlineVariant,
            width: selected ? 1.5 : 1,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Text(
              name,
              style: n.text.titleSmall?.copyWith(
                fontWeight: selected ? FontWeight.w700 : FontWeight.w600,
              ),
            ),
            if (description != null && description.isNotEmpty) ...<Widget>[
              const SizedBox(height: 2),
              Text(
                description,
                style: n.text.bodySmall?.copyWith(
                  color: n.colors.onSurfaceVariant,
                ),
              ),
            ],
            if (tags.isNotEmpty) ...<Widget>[
              const SizedBox(height: BgSpace.xs),
              Wrap(
                spacing: BgSpace.xs,
                runSpacing: BgSpace.xs,
                children: <Widget>[
                  for (final String tag in tags.take(4))
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: BgSpace.sm,
                        vertical: 2,
                      ),
                      decoration: BoxDecoration(
                        color: n.colors.surfaceContainer,
                        borderRadius: BgSpace.brSm,
                      ),
                      child: Text(tag, style: n.text.labelSmall),
                    ),
                ],
              ),
            ],
          ],
        ),
      ),
    ),
  );
}

Widget _buildTrackRow(A2uiNode n) {
  final String title = n.stringOr('title', 'Untitled');
  final String artist = n.stringOr('artist', 'Unknown artist');
  final String roleLabel =
      n.stringOr('roleLabel', TrackRole.from(n.string('role')).label);
  final String? durationDisplay = n.string('durationDisplay');
  final String? why = n.string('why');
  final bool loved = n.boolean('loved');
  final bool skipped = n.boolean('skipped');
  final VoidCallback? onOpen = n.onTap('onOpen') ?? n.onTap('action');
  final VoidCallback? onLove = n.onTap('onLove');
  final VoidCallback? onSkip = n.onTap('onSkip');

  return InkWell(
    onTap: onOpen,
    child: Padding(
      padding: const EdgeInsets.symmetric(
        horizontal: BgSpace.lg,
        vertical: BgSpace.md,
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Container(
            padding: const EdgeInsets.symmetric(
              horizontal: BgSpace.sm,
              vertical: 2,
            ),
            decoration: BoxDecoration(
              color: n.colors.surfaceContainer,
              borderRadius: BgSpace.brSm,
              border: Border.all(color: n.colors.outlineVariant),
            ),
            child: Text(roleLabel, style: n.text.labelSmall),
          ),
          const SizedBox(width: BgSpace.md),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                Text(title, style: n.text.titleSmall),
                Text(
                  artist,
                  style: n.text.bodySmall?.copyWith(
                    color: n.colors.onSurfaceVariant,
                  ),
                ),
                if (why != null && why.isNotEmpty) ...<Widget>[
                  const SizedBox(height: 2),
                  Text(
                    why,
                    style: n.text.bodySmall,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              ],
            ),
          ),
          if (durationDisplay != null && durationDisplay.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(right: BgSpace.sm),
              child: Text(durationDisplay, style: n.text.labelSmall),
            ),
          if (onLove != null)
            IconButton(
              icon: Icon(
                loved ? Icons.favorite : Icons.favorite_border,
                size: 18,
              ),
              tooltip: 'Love track',
              onPressed: onLove,
            ),
          if (onSkip != null)
            IconButton(
              icon: Icon(
                skipped ? Icons.skip_next : Icons.skip_next_outlined,
                size: 18,
              ),
              tooltip: 'Skip track',
              onPressed: onSkip,
            ),
        ],
      ),
    ),
  );
}

Widget _buildAlmanacEntry(A2uiNode n) {
  final String title = n.stringOr('title', n.stringOr('headline', 'Untitled set'));
  final String? subtitle = n.string('subtitle') ?? n.string('headline');
  final String? createdLabel = n.string('createdLabel') ?? n.string('createdAt');
  final String? themeName = n.string('themeName');
  final String? badge = n.string('badge');
  final int trackCount = (n.number('trackCount') ?? 0).round();
  final VoidCallback? onOpen = n.onTap('onOpen') ?? n.onTap('action');

  return Material(
    color: n.colors.surface,
    borderRadius: BgSpace.brSm,
    child: InkWell(
      onTap: onOpen,
      borderRadius: BgSpace.brSm,
      child: Container(
        padding: const EdgeInsets.all(BgSpace.lg),
        decoration: BoxDecoration(
          borderRadius: BgSpace.brSm,
          border: Border.all(color: n.colors.outlineVariant),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(title, style: n.text.titleMedium),
                ),
                if (createdLabel != null && createdLabel.isNotEmpty)
                  Text(
                    createdLabel,
                    style: n.text.labelSmall?.copyWith(
                      color: n.colors.onSurfaceVariant,
                    ),
                  ),
              ],
            ),
            if (subtitle != null && subtitle.isNotEmpty) ...<Widget>[
              const SizedBox(height: 2),
              Text(subtitle, style: n.text.bodySmall),
            ],
            const SizedBox(height: BgSpace.sm),
            Wrap(
              spacing: BgSpace.xs,
              runSpacing: BgSpace.xs,
              children: <Widget>[
                if (themeName != null && themeName.isNotEmpty)
                  Text(themeName, style: n.text.labelSmall),
                if (trackCount > 0)
                  Text('$trackCount tracks', style: n.text.labelSmall),
                if (badge != null && badge.isNotEmpty)
                  Text(badge, style: n.text.labelSmall),
              ],
            ),
          ],
        ),
      ),
    ),
  );
}

/// The full BAROGROOVE catalog: A2UI primitives plus the domain components
/// declared by the Python side, including live AI Telemetry Inspector nodes.
A2uiCatalog buildBarogrooveCatalog() =>
    A2uiCatalog(basicComponents()).merge(<String, A2uiComponentBuilder>{
      'SkyDial': _buildSkyDial,
      'SkyDialSpoke': _buildSkyDialSpoke,
      'ThemeChips': (A2uiNode n) => ThemeChipsComponent(node: n),
      'ThemeChip': _buildThemeChip,
      'GenreCorridor': (A2uiNode n) => GenreCorridorComponent(node: n),
      'GenreOption': _buildGenreOption,
      'TrackList': (A2uiNode n) => TrackListComponent(node: n),
      'TrackRow': _buildTrackRow,
      'RationaleCard': (A2uiNode n) => RationaleCardComponent(node: n),
      'AlmanacTimeline': (A2uiNode n) => AlmanacTimelineComponent(node: n),
      'AlmanacEntry': _buildAlmanacEntry,
      'TelemetryInspector': (A2uiNode n) => TelemetryInspectorA2uiWidget(node: n),
      'TelemetryEntry': (A2uiNode n) => TelemetryEntryA2uiWidget(node: n),
    });

