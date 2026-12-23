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
};

export const LOCALES: Record<LocaleCode, Strings> = { en: EN, fr: FR, nl: NL };

export function normalizeLocale(raw: string | null | undefined): LocaleCode {
  const s = (raw ?? '').trim().toLowerCase().slice(0, 2);
  if (s === 'fr') return 'fr';
  if (s === 'nl') return 'nl';
  return 'en';
}
