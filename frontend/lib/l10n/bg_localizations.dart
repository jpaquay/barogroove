/// Zero-codegen typed localization layer for BAROGROOVE (`en`, `fr`, `nl`).
///
/// Persists the user's selected locale in `shared_preferences` via
/// [localeProvider] and avoids adding `flutter_localizations` or codegen
/// dependencies to `pubspec.yaml`.
library;

import 'dart:async';

import 'package:flutter/cupertino.dart'
    show CupertinoLocalizations, DefaultCupertinoLocalizations;
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../app_theme.dart';

/// Supported UI locales.
enum BgLocale {
  en('en', 'EN', 'English'),
  fr('fr', 'FR', 'Français'),
  nl('nl', 'NL', 'Nederlands');

  const BgLocale(this.code, this.shortLabel, this.nativeName);

  final String code;
  final String shortLabel;
  final String nativeName;

  static const BgLocale fallback = BgLocale.en;

  static const List<Locale> supportedLocales = <Locale>[
    Locale('en'),
    Locale('fr'),
    Locale('nl'),
  ];

  Locale get flutterLocale => Locale(code);

  static BgLocale? byCode(String? raw) {
    final String normalized = (raw ?? '').trim().toLowerCase();
    for (final BgLocale locale in BgLocale.values) {
      if (locale.code == normalized) return locale;
    }
    return null;
  }
}

/// Typed copy bundle for a single [BgLocale].
@immutable
class BgLocalizations {
  const BgLocalizations({
    required this.locale,
    required this.navForge,
    required this.navSet,
    required this.navAlmanac,
    required this.navDataViz,
    required this.navSettings,
    required this.forgeHeading,
    required this.almanacHeading,
    required this.almanacSubtitle,
    required this.dataVizHeading,
    required this.dataVizShortcut,
    required this.almanacModeForged,
    required this.almanacModeCatalog,
    required this.almanacModeCohort,
    required this.barometerTitle,
    required this.barometerFalling,
    required this.barometerSteady,
    required this.barometerRising,
    required this.offlineDeckHeading,
    required this.offlineSnapshotBadge,
    required this.offlineDeckEmptyTitle,
    required this.offlineDeckEmptyBody,
    required this.offlineDeckRemove,
    required this.offlineDeckClose,
    required this.offlinePostcardCached,
    required this.offlineNoTracksSaved,
    required this.emptyForgedTitle,
    required this.emptyForgedBody,
    required this.emptyForgedCta,
    required this.languageSwitcherLabel,
  });

  final BgLocale locale;

  // Navigation destinations
  final String navForge;
  final String navSet;
  final String navAlmanac;
  final String navDataViz;
  final String navSettings;

  // Primary headings
  final String forgeHeading;
  final String almanacHeading;
  final String almanacSubtitle;
  final String dataVizHeading;
  final String dataVizShortcut;

  // Almanac modes
  final String almanacModeForged;
  final String almanacModeCatalog;
  final String almanacModeCohort;

  // Barometer labels
  final String barometerTitle;
  final String barometerFalling;
  final String barometerSteady;
  final String barometerRising;

  // Offline saved-playlist deck
  final String offlineDeckHeading;
  final String offlineSnapshotBadge;
  final String offlineDeckEmptyTitle;
  final String offlineDeckEmptyBody;
  final String offlineDeckRemove;
  final String offlineDeckClose;
  final String offlinePostcardCached;
  final String offlineNoTracksSaved;

  // Empty states
  final String emptyForgedTitle;
  final String emptyForgedBody;
  final String emptyForgedCta;

  // Switcher label
  final String languageSwitcherLabel;

  String offlineDeckTracksLabel(int count) => switch (locale) {
        BgLocale.en => count == 1 ? '1 track' : '$count tracks',
        BgLocale.fr => count == 1 ? '1 titre' : '$count titres',
        BgLocale.nl => count == 1 ? '1 nummer' : '$count nummers',
      };

  String offlineDeckMinutesLabel(int minutes) => '$minutes min';

  static const BgLocalizations _en = BgLocalizations(
    locale: BgLocale.en,
    navForge: 'Forge',
    navSet: 'Set',
    navAlmanac: 'Almanac',
    navDataViz: 'Data Viz',
    navSettings: 'Settings',
    forgeHeading: 'Sky Forge',
    almanacHeading: 'Sonic Almanac',
    almanacSubtitle:
        'Your forged weather-inspired sets, 15-year listening catalog, and cohort matcher.',
    dataVizHeading: 'Data Viz',
    dataVizShortcut: 'Data Viz & Live QnA →',
    almanacModeForged: 'Forged Daylists',
    almanacModeCatalog: 'Scrobble Catalog',
    almanacModeCohort: 'Cohort Matcher',
    barometerTitle: 'Pressure trend · 6 h',
    barometerFalling: 'Falling',
    barometerSteady: 'Steady',
    barometerRising: 'Rising',
    offlineDeckHeading: 'Saved offline deck',
    offlineSnapshotBadge: 'Offline snapshot',
    offlineDeckEmptyTitle: 'No offline snapshots saved yet',
    offlineDeckEmptyBody:
        'Saved forged sets stay readable here when the network is unavailable.',
    offlineDeckRemove: 'Remove snapshot',
    offlineDeckClose: 'Close',
    offlinePostcardCached: 'SVG cached',
    offlineNoTracksSaved: 'No track summaries stored in this snapshot.',
    emptyForgedTitle: 'No forged sets in your Almanac yet',
    emptyForgedBody:
        'Head to the Forge screen or speak to the Gemini Live Advisor to craft your first weather-inspired Daylist.',
    emptyForgedCta: 'Go to Forge',
    languageSwitcherLabel: 'Language',
  );

  static const BgLocalizations _fr = BgLocalizations(
    locale: BgLocale.fr,
    navForge: 'Forge',
    navSet: 'Set',
    navAlmanac: 'Almanach',
    navDataViz: 'Data Viz',
    navSettings: 'Réglages',
    forgeHeading: 'Forge du Ciel',
    almanacHeading: 'Almanach Sonore',
    almanacSubtitle:
        'Vos sets inspirés par la météo, votre catalogue d’écoute sur 15 ans et le comparateur.',
    dataVizHeading: 'Visualisation',
    dataVizShortcut: 'Data Viz & QnA en direct →',
    almanacModeForged: 'Listes forgées',
    almanacModeCatalog: 'Catalogue Scrobbles',
    almanacModeCohort: 'Comparateur',
    barometerTitle: 'Tendance barométrique · 6 h',
    barometerFalling: 'En baisse',
    barometerSteady: 'Stable',
    barometerRising: 'En hausse',
    offlineDeckHeading: 'Jeu hors ligne enregistré',
    offlineSnapshotBadge: 'Instantané hors ligne',
    offlineDeckEmptyTitle: 'Aucun instantané hors ligne',
    offlineDeckEmptyBody:
        'Les sets forgés enregistrés restent consultables ici sans réseau.',
    offlineDeckRemove: 'Supprimer l’instantané',
    offlineDeckClose: 'Fermer',
    offlinePostcardCached: 'SVG en cache',
    offlineNoTracksSaved: 'Aucun résumé de titre dans cet instantané.',
    emptyForgedTitle: 'Aucun set forgé dans votre Almanach',
    emptyForgedBody:
        'Ouvrez la Forge ou parlez au conseiller Gemini Live pour créer votre première Daylist météo.',
    emptyForgedCta: 'Aller à la Forge',
    languageSwitcherLabel: 'Langue',
  );

  static const BgLocalizations _nl = BgLocalizations(
    locale: BgLocale.nl,
    navForge: 'Forge',
    navSet: 'Set',
    navAlmanac: 'Almanak',
    navDataViz: 'Data Viz',
    navSettings: 'Instellingen',
    forgeHeading: 'Luchtsmederij',
    almanacHeading: 'Klankalmanak',
    almanacSubtitle:
        'Je gesmede weersets, 15-jarige luistercatalogus en cohortvergelijker.',
    dataVizHeading: 'Datavisualisatie',
    dataVizShortcut: 'Data Viz & Live QnA →',
    almanacModeForged: 'Gesmede sets',
    almanacModeCatalog: 'Scrobble-catalogus',
    almanacModeCohort: 'Cohortvergelijker',
    barometerTitle: 'Luchtdruktrend · 6 u',
    barometerFalling: 'Dalend',
    barometerSteady: 'Stabiel',
    barometerRising: 'Stijgend',
    offlineDeckHeading: 'Opgeslagen offline deck',
    offlineSnapshotBadge: 'Offline momentopname',
    offlineDeckEmptyTitle: 'Nog geen offline momentopnamen',
    offlineDeckEmptyBody:
        'Opgeslagen gesmede sets blijven hier leesbaar wanneer je offline bent.',
    offlineDeckRemove: 'Momentopname verwijderen',
    offlineDeckClose: 'Sluiten',
    offlinePostcardCached: 'SVG gecacht',
    offlineNoTracksSaved: 'Geen nummersamenvattingen in deze momentopname.',
    emptyForgedTitle: 'Nog geen gesmede sets in je Almanak',
    emptyForgedBody:
        'Ga naar Forge of spreek met de Gemini Live-adviseur om je eerste weer-Daylist te maken.',
    emptyForgedCta: 'Ga naar Forge',
    languageSwitcherLabel: 'Taal',
  );

  static BgLocalizations forLocale(BgLocale locale) => switch (locale) {
        BgLocale.en => _en,
        BgLocale.fr => _fr,
        BgLocale.nl => _nl,
      };

  static BgLocalizations of(WidgetRef ref) => ref.watch(bgL10nProvider);

  static const LocalizationsDelegate<BgLocalizations> delegate =
      _BgLocalizationsDelegate();

  /// Delegates wired into `MaterialApp` so `fr`/`nl` locales resolve cleanly
  /// without adding `flutter_localizations` to `pubspec.yaml`.
  static const List<LocalizationsDelegate<dynamic>> delegates =
      <LocalizationsDelegate<dynamic>>[
    delegate,
    _FallbackMaterialLocalizationsDelegate(),
    _FallbackCupertinoLocalizationsDelegate(),
    _FallbackWidgetsLocalizationsDelegate(),
  ];
}

class _BgLocalizationsDelegate extends LocalizationsDelegate<BgLocalizations> {
  const _BgLocalizationsDelegate();

  @override
  bool isSupported(Locale locale) =>
      BgLocale.byCode(locale.languageCode) != null;

  @override
  Future<BgLocalizations> load(Locale locale) {
    final BgLocale resolved =
        BgLocale.byCode(locale.languageCode) ?? BgLocale.fallback;
    return SynchronousFuture<BgLocalizations>(
      BgLocalizations.forLocale(resolved),
    );
  }

  @override
  bool shouldReload(covariant LocalizationsDelegate<BgLocalizations> old) =>
      false;
}

class _FallbackMaterialLocalizationsDelegate
    extends LocalizationsDelegate<MaterialLocalizations> {
  const _FallbackMaterialLocalizationsDelegate();

  @override
  bool isSupported(Locale locale) => true;

  @override
  Future<MaterialLocalizations> load(Locale locale) =>
      DefaultMaterialLocalizations.load(locale);

  @override
  bool shouldReload(
          covariant LocalizationsDelegate<MaterialLocalizations> old) =>
      false;
}

class _FallbackCupertinoLocalizationsDelegate
    extends LocalizationsDelegate<CupertinoLocalizations> {
  const _FallbackCupertinoLocalizationsDelegate();

  @override
  bool isSupported(Locale locale) => true;

  @override
  Future<CupertinoLocalizations> load(Locale locale) =>
      DefaultCupertinoLocalizations.load(locale);

  @override
  bool shouldReload(
          covariant LocalizationsDelegate<CupertinoLocalizations> old) =>
      false;
}

class _FallbackWidgetsLocalizationsDelegate
    extends LocalizationsDelegate<WidgetsLocalizations> {
  const _FallbackWidgetsLocalizationsDelegate();

  @override
  bool isSupported(Locale locale) => true;

  @override
  Future<WidgetsLocalizations> load(Locale locale) =>
      DefaultWidgetsLocalizations.load(locale);

  @override
  bool shouldReload(
          covariant LocalizationsDelegate<WidgetsLocalizations> old) =>
      false;
}

/// Riverpod notifier managing and persisting the active [BgLocale].
class LocaleNotifier extends StateNotifier<BgLocale> {
  LocaleNotifier({Future<SharedPreferences>? preferences})
      : _preferences = preferences ?? SharedPreferences.getInstance(),
        super(BgLocale.fallback) {
    restored = _restore();
  }

  static const String storageKey = 'bg.locale.code';

  final Future<SharedPreferences> _preferences;
  bool _hasLocalWrite = false;

  /// Completes once the persisted locale code (if any) has been restored.
  late final Future<void> restored;

  Future<void> _restore() async {
    try {
      final SharedPreferences prefs = await _preferences;
      final BgLocale? stored = BgLocale.byCode(prefs.getString(storageKey));
      if (stored != null && !_hasLocalWrite && mounted) {
        state = stored;
      }
    } catch (_) {
      // Storage unavailable — keep the default locale.
    }
  }

  Future<void> setLocale(BgLocale locale) async {
    _hasLocalWrite = true;
    if (mounted) state = locale;
    try {
      final SharedPreferences prefs = await _preferences;
      await prefs.setString(storageKey, locale.code);
    } catch (_) {
      // Best-effort persistence.
    }
  }
}

final StateNotifierProvider<LocaleNotifier, BgLocale> localeProvider =
    StateNotifierProvider<LocaleNotifier, BgLocale>(
  (Ref ref) => LocaleNotifier(),
);

final Provider<BgLocalizations> bgL10nProvider = Provider<BgLocalizations>(
  (Ref ref) => BgLocalizations.forLocale(ref.watch(localeProvider)),
);

/// Compact `EN / FR / NL` switcher with >= 48dp touch targets and semantics.
///
/// Use [compact] = `true` in narrow `< 900px` app bars to present a single
/// 48×48dp menu button; use `false` on desktop or inline bars to show all three
/// options in a `Wrap`-safe row.
class LanguageSwitcherChip extends ConsumerWidget {
  const LanguageSwitcherChip({this.compact = false, super.key});

  static const Key switcherKey = Key('bg.l10n.switcher');

  static Key chipKeyFor(BgLocale locale) => Key('bg.l10n.${locale.code}');

  final bool compact;

  void _selectLocale(WidgetRef ref, BgLocale locale) {
    unawaited(HapticFeedback.selectionClick());
    unawaited(ref.read(localeProvider.notifier).setLocale(locale));
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final BgLocale current = ref.watch(localeProvider);
    final BgLocalizations l10n = BgLocalizations.forLocale(current);
    final BgColors bg = Theme.of(context).bg;

    if (compact) {
      return Semantics(
        button: true,
        label: '${l10n.languageSwitcherLabel}: ${current.nativeName}',
        child: PopupMenuButton<BgLocale>(
          key: switcherKey,
          tooltip: '${l10n.languageSwitcherLabel}: ${current.nativeName}',
          initialValue: current,
          position: PopupMenuPosition.under,
          onSelected: (BgLocale locale) => _selectLocale(ref, locale),
          itemBuilder: (BuildContext context) => <PopupMenuEntry<BgLocale>>[
            for (final BgLocale locale in BgLocale.values)
              PopupMenuItem<BgLocale>(
                key: chipKeyFor(locale),
                value: locale,
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    SizedBox(
                      width: 28,
                      child: Text(
                        locale.shortLabel,
                        style: BgText.meta(context)?.copyWith(
                          color: locale == current ? bg.accent : bg.inkPrimary,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                    const SizedBox(width: BgSpace.sm),
                    Text(locale.nativeName, style: BgText.body(context)),
                    if (locale == current) ...<Widget>[
                      const SizedBox(width: BgSpace.sm),
                      Icon(Icons.check, size: BgIcon.inline, color: bg.accent),
                    ],
                  ],
                ),
              ),
          ],
          child: ConstrainedBox(
            constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
            child: Center(
              child: Container(
                padding: const EdgeInsets.symmetric(
                  horizontal: BgSpace.sm,
                  vertical: BgSpace.xs,
                ),
                decoration: BoxDecoration(
                  color: bg.surfaceSunken,
                  borderRadius: BgSpace.brSm,
                  border: Border.all(color: bg.hairline),
                ),
                child: Text(
                  current.shortLabel,
                  style: BgText.meta(context)?.copyWith(
                    color: bg.inkPrimary,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            ),
          ),
        ),
      );
    }

    return Semantics(
      container: true,
      label: l10n.languageSwitcherLabel,
      child: Wrap(
        key: switcherKey,
        spacing: BgSpace.xxs,
        runSpacing: BgSpace.xxs,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: <Widget>[
          for (final BgLocale locale in BgLocale.values)
            _LocaleOptionChip(
              locale: locale,
              selected: locale == current,
              onTap: () => _selectLocale(ref, locale),
            ),
        ],
      ),
    );
  }
}

class _LocaleOptionChip extends StatelessWidget {
  const _LocaleOptionChip({
    required this.locale,
    required this.selected,
    required this.onTap,
  });

  final BgLocale locale;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final BgColors bg = Theme.of(context).bg;
    return Semantics(
      button: true,
      selected: selected,
      label: '${locale.nativeName} (${locale.shortLabel})',
      child: Tooltip(
        message: locale.nativeName,
        child: Material(
          color: Colors.transparent,
          child: InkWell(
            key: LanguageSwitcherChip.chipKeyFor(locale),
            borderRadius: BgSpace.brSm,
            onTap: onTap,
            child: ConstrainedBox(
              constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
              child: Center(
                child: Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: BgSpace.sm,
                    vertical: BgSpace.xs,
                  ),
                  decoration: BoxDecoration(
                    color: selected ? bg.accentWash : Colors.transparent,
                    borderRadius: BgSpace.brSm,
                    border: Border.all(
                      color: selected ? bg.accent : bg.hairline,
                    ),
                  ),
                  child: Text(
                    locale.shortLabel,
                    style: BgText.meta(context)?.copyWith(
                      color: selected ? bg.accent : bg.inkSecondary,
                      fontWeight: selected ? FontWeight.w600 : FontWeight.w500,
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
