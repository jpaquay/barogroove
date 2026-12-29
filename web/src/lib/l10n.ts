export type LocaleCode = 'en' | 'fr' | 'nl';

export interface Strings {
  stageTab: string;
  almanacTab: string;
  settingsBtn: string;
  skyAudioOn: string;
  skyAudioOff: string;
  teleport: string;
  forgeBtn: string;
  forgingBtn: string;
  flipFalling: string;
  flipRising: string;
  flipSteady: string;
  timedSet: string;
  postcard: string;
  saveOffline: string;
  savedOffline: string;
  exportM3u: string;
  askAdvisor: string;
  signInBanner: string;
  almanacEmptyTitle: string;
  almanacEmptyBody: string;
  refreshAlmanac: string;
  syncingAlmanac: string;
  lovedTracks: string;
  skipToMain: string;
  primaryNavLabel: string;
  discoverBtn: string;
  paletteToggleLabel: string;
  closeBtn: string;
  dismissBtn: string;
  privacyBtn: string;
  cookiesBtn: string;
  settingsTitle: string;
  lastfmUsernameLabel: string;
  discoverTitle: string;
  barometerSectionLabel: string;
  barometerSliderLabel: string;
  barometerScrubberLabel: string;
  geocacheSectionLabel: string;
  geocacheSelectLabel: string;
  themePadSectionLabel: string;
  deckSectionLabel: string;
  loveTrack: string;
  skipTrack: string;
  prevTrack: string;
  playPreview: string;
  pausePreview: string;
  nextTrack: string;
  advisorTitle: string;
  advisorInputLabel: string;
  advisorCloseLabel: string;
  almanacQnaLabel: string;
  postcardTitle: string;
  askAiShort: string;
  jumpNavLabel: string;
  jumpSky: string;
  jumpTheme: string;
  jumpSetlist: string;
  backToTop: string;
}

const EN: Strings = {
  stageTab: 'STAGE',
  almanacTab: 'ALMANAC',
  settingsBtn: 'SETUP',
  skyAudioOn: 'SKY AUDIO ON',
  skyAudioOff: 'SKY AUDIO',
  teleport: 'TELEPORT',
  forgeBtn: 'FORGE SETLIST',
  forgingBtn: 'FORGING...',
  flipFalling: 'Storm Front (-6.5 hPa)',
  flipRising: 'Clearing Ridge (+5.5 hPa)',
  flipSteady: 'Flat Grey (0.0 hPa)',
  timedSet: 'Play Into the Front',
  postcard: 'Postcard',
  saveOffline: 'Save Offline',
  savedOffline: 'Saved',
  exportM3u: 'M3U8',
  askAdvisor: 'Ask BAROGROOVE (⌘K)',
  signInBanner: 'Zero-credential mode · Play immediately or sign in under SETUP to bind Last.fm & Spotify.',
  almanacEmptyTitle: 'Your 15-Year Sonic Almanac awaits',
  almanacEmptyBody: 'Sign in with Google and pair Last.fm under SETUP to inspect your personal listening history, 9x7 Ridge Regression Nudge Matrix, and BigQuery Data QnA.',
  refreshAlmanac: 'Refresh & Sync',
  syncingAlmanac: 'Syncing...',
  lovedTracks: 'LOVED TRACKS',
  skipToMain: 'Skip to main content',
  primaryNavLabel: 'Primary views',
  discoverBtn: 'DISCOVER',
  paletteToggleLabel: 'Cycle studio palette',
  closeBtn: 'Close',
  dismissBtn: 'Dismiss',
  privacyBtn: 'Privacy',
  cookiesBtn: 'Cookies',
  settingsTitle: 'STUDIO SETUP & PAIRING',
  lastfmUsernameLabel: 'Last.fm username',
  discoverTitle: 'Catch a song or hum -> Forge a setlist',
  barometerSectionLabel: 'Barometric Instrument',
  barometerSliderLabel: '6-hour barometric pressure trend in hPa',
  barometerScrubberLabel: 'Pressure trend scrubber',
  geocacheSectionLabel: 'Street-Art Geo-Cache Landmark',
  geocacheSelectLabel: 'Select Street-Art Landmark',
  themePadSectionLabel: 'Theme and Genre Corridor Pad',
  deckSectionLabel: 'Setlist Audio Deck',
  loveTrack: 'Love track',
  skipTrack: 'Skip track',
  prevTrack: 'Previous track',
  playPreview: 'Play preview',
  pausePreview: 'Pause preview',
  nextTrack: 'Next track',
  advisorTitle: 'GEMINI HELIUM ADVISOR',
  advisorInputLabel: 'Ask BAROGROOVE advisor',
  advisorCloseLabel: 'Close advisor',
  almanacQnaLabel: 'Ask BigQuery Data QnA about your listening history',
  postcardTitle: 'BAROGRAPH POSTCARD (1200×630 SVG)',
  askAiShort: 'ASK AI',
  jumpNavLabel: 'Jump to Stage section',
  jumpSky: 'Sky & Dial',
  jumpTheme: 'Theme & Forge',
  jumpSetlist: 'Setlist',
  backToTop: 'Back to top',
};

const FR: Strings = {
  stageTab: 'SCÈNE',
  almanacTab: 'ALMANACH',
  settingsBtn: 'CONFIG',
  skyAudioOn: 'AUDIO CIEL ACTIF',
  skyAudioOff: 'AUDIO CIEL',
  teleport: 'TÉLÉPORTER',
  forgeBtn: 'FORGER LE SET',
  forgingBtn: 'FORGE EN COURS...',
  flipFalling: 'Front Orageux (-6.5 hPa)',
  flipRising: 'Crête Claire (+5.5 hPa)',
  flipSteady: 'Gris Plat (0.0 hPa)',
  timedSet: 'Jouer Vers le Front',
  postcard: 'Carte Postale',
  saveOffline: 'Sauver Hors-Ligne',
  savedOffline: 'Sauvé',
  exportM3u: 'M3U8',
  askAdvisor: 'Demander à BAROGROOVE (⌘K)',
  signInBanner: 'Mode sans identifiants · Écoutez tout de suite ou connectez Last.fm & Spotify via CONFIG.',
  almanacEmptyTitle: 'Votre Almanach Sonore sur 15 ans',
  almanacEmptyBody: 'Connectez-vous avec Google et Last.fm via CONFIG pour explorer votre historique, votre matrice Ridge 9x7 et Data QnA.',
  refreshAlmanac: 'Actualiser & Sync',
  syncingAlmanac: 'Synchro...',
  lovedTracks: 'TITRES AIMÉS',
  skipToMain: 'Aller au contenu principal',
  primaryNavLabel: 'Vues principales',
  discoverBtn: 'DÉCOUVRIR',
  paletteToggleLabel: 'Changer la palette du studio',
  closeBtn: 'Fermer',
  dismissBtn: 'Ignorer',
  privacyBtn: 'Confidentialité',
  cookiesBtn: 'Cookies',
  settingsTitle: 'CONFIGURATION & APPARIEMENT',
  lastfmUsernameLabel: "Nom d'utilisateur Last.fm",
  discoverTitle: 'Reconnaître un titre ou fredonner -> Forger un set',
  barometerSectionLabel: 'Instrument Barométrique',
  barometerSliderLabel: 'Tendance de pression barométrique sur 6 heures en hPa',
  barometerScrubberLabel: 'Curseur de tendance de pression',
  geocacheSectionLabel: 'Géo-Cache Street-Art',
  geocacheSelectLabel: 'Choisir un lieu Street-Art',
  themePadSectionLabel: 'Thème et Corridor de Genre',
  deckSectionLabel: 'Platine Setlist Audio',
  loveTrack: 'Aimer le titre',
  skipTrack: 'Ignorer le titre',
  prevTrack: 'Titre précédent',
  playPreview: "Lire l'extrait",
  pausePreview: "Mettre l'extrait en pause",
  nextTrack: 'Titre suivant',
  advisorTitle: 'CONSEILLER GEMINI HELIUM',
  advisorInputLabel: 'Interroger le conseiller BAROGROOVE',
  advisorCloseLabel: 'Fermer le conseiller',
  almanacQnaLabel: 'Interroger BigQuery Data QnA sur votre historique',
  postcardTitle: 'CARTE POSTALE BAROGRAPHE (SVG 1200×630)',
  askAiShort: 'IA',
  jumpNavLabel: 'Aller à une section de la scène',
  jumpSky: 'Ciel & Cadran',
  jumpTheme: 'Thème & Forge',
  jumpSetlist: 'Setlist',
  backToTop: 'Haut de page',
};

const NL: Strings = {
  stageTab: 'PODIUM',
  almanacTab: 'ALMANAK',
  settingsBtn: 'INSTELLINGEN',
  skyAudioOn: 'LUCHT AUDIO AAN',
  skyAudioOff: 'LUCHT AUDIO',
  teleport: 'TELEPORTEER',
  forgeBtn: 'SMEED SETLIST',
  forgingBtn: 'SMEDEN...',
  flipFalling: 'Stormfront (-6.5 hPa)',
  flipRising: 'Opklaring (+5.5 hPa)',
  flipSteady: 'Vlak Grijs (0.0 hPa)',
  timedSet: 'Speel Naar Het Front',
  postcard: 'Ansichtkaart',
  saveOffline: 'Offline Opslaan',
  savedOffline: 'Opgeslagen',
  exportM3u: 'M3U8',
  askAdvisor: 'Vraag BAROGROOVE (⌘K)',
  signInBanner: 'Zonder inloggen actief · Speel direct of koppel Last.fm & Spotify via INSTELLINGEN.',
  almanacEmptyTitle: 'Jouw 15-Jarige Sonische Almanak',
  almanacEmptyBody: 'Log in met Google en koppel Last.fm via INSTELLINGEN voor je persoonlijke geschiedenis, 9x7 Ridge-matrix en BigQuery QnA.',
  refreshAlmanac: 'Vernieuwen & Sync',
  syncingAlmanac: 'Synchroniseren...',
  lovedTracks: 'GELIEFDE NUMMERS',
  skipToMain: 'Ga naar hoofdinhoud',
  primaryNavLabel: 'Hoofdweergaven',
  discoverBtn: 'ONTDEK',
  paletteToggleLabel: 'Wissel studiopalet',
  closeBtn: 'Sluiten',
  dismissBtn: 'Sluiten',
  privacyBtn: 'Privacy',
  cookiesBtn: 'Cookies',
  settingsTitle: 'STUDIO-INSTELLINGEN & KOPPELING',
  lastfmUsernameLabel: 'Last.fm-gebruikersnaam',
  discoverTitle: 'Herken een nummer of neurie -> Smeed een setlist',
  barometerSectionLabel: 'Barometrisch Instrument',
  barometerSliderLabel: 'Barometrische druktrend over 6 uur in hPa',
  barometerScrubberLabel: 'Schuifregelaar voor druktrend',
  geocacheSectionLabel: 'Street-Art Geo-Cache Locatie',
  geocacheSelectLabel: 'Kies een Street-Art-locatie',
  themePadSectionLabel: 'Thema en Genrecorridor',
  deckSectionLabel: 'Setlist Audiodeck',
  loveTrack: 'Nummer liken',
  skipTrack: 'Nummer overslaan',
  prevTrack: 'Vorig nummer',
  playPreview: 'Fragment afspelen',
  pausePreview: 'Fragment pauzeren',
  nextTrack: 'Volgend nummer',
  advisorTitle: 'GEMINI HELIUM ADVISEUR',
  advisorInputLabel: 'Stel een vraag aan de BAROGROOVE-adviseur',
  advisorCloseLabel: 'Sluit adviseur',
  almanacQnaLabel: 'Vraag BigQuery Data QnA over je luistergeschiedenis',
  postcardTitle: 'BAROGRAAF ANSICHTKAART (1200×630 SVG)',
  askAiShort: 'AI',
  jumpNavLabel: 'Ga naar podiumsectie',
  jumpSky: 'Hemel & Wijzer',
  jumpTheme: 'Thema & Forge',
  jumpSetlist: 'Setlist',
  backToTop: 'Naar boven',
};

export const LOCALES: Record<LocaleCode, Strings> = { en: EN, fr: FR, nl: NL };

export function normalizeLocale(raw: string | null | undefined): LocaleCode {
  const s = (raw ?? '').trim().toLowerCase().slice(0, 2);
  if (s === 'fr') return 'fr';
  if (s === 'nl') return 'nl';
  return 'en';
}
