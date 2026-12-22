// Web Speech API wrapper using standard browser SpeechRecognition / webkitSpeechRecognition.
// Replaces legacy Dart `dart:html` bindings with zero deprecated browser APIs.

export interface SpeechRecognitionResultEvent {
  results: ArrayLike<ArrayLike<{ transcript: string }>>;
}

interface SpeechRecognitionInstance {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((ev: SpeechRecognitionResultEvent) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechCtor = new () => SpeechRecognitionInstance;

function getSpeechCtor(): SpeechCtor | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as Record<string, unknown>;
  const ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
  return typeof ctor === 'function' ? (ctor as SpeechCtor) : null;
}

export function isVoiceSupported(): boolean {
  return getSpeechCtor() !== null;
}

export function startVoiceCapture(options: {
  lang?: string;
  onTranscript: (text: string) => void;
  onError?: (reason: string) => void;
  onEnd?: () => void;
}): () => void {
  const Ctor = getSpeechCtor();
  if (!Ctor) {
    options.onError?.('Speech recognition unavailable in this browser');
    options.onEnd?.();
    return () => {};
  }

  const recognition = new Ctor();
  recognition.lang = options.lang || 'en-US';
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;

  recognition.onresult = (ev) => {
    const first = ev.results?.[0]?.[0]?.transcript?.trim();
    if (first) options.onTranscript(first);
  };
  recognition.onerror = (ev) => {
    options.onError?.(ev?.error || 'speech_error');
  };
  recognition.onend = () => {
    options.onEnd?.();
  };

  try {
    recognition.start();
  } catch (err) {
    options.onError?.(err instanceof Error ? err.message : 'speech_start_failed');
    options.onEnd?.();
  }

  return () => {
    try {
      recognition.stop();
    } catch {
      // ignore stop errors on already-ended sessions
    }
  };
}
