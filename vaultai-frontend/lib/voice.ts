// Pure helpers for voice input (V6). No browser objects are touched here, so they are easy to reason about.

export const MAX_RECORD_SECONDS = 60;   // the server accepts a little more; the recorder stops itself here
export const MIN_RECORD_MS = 700;       // anything shorter is a mis-tap, not speech
export const MIN_AUDIO_BYTES = 1000;

export type VoiceLanguage = "auto" | "en" | "hi";
export const LANGUAGE_STORAGE_KEY = "vaultai_voice_lang";

// English is the default: automatic detection is unreliable on short clips with an Indian accent (it once heard
// an English sentence as Icelandic), so people opt in to Hindi or Auto.
export const DEFAULT_LANGUAGE: VoiceLanguage = "en";

export const LANGUAGE_OPTIONS: { value: VoiceLanguage; label: string }[] = [
  { value: "auto", label: "Auto-detect" },
  { value: "en", label: "English" },
  { value: "hi", label: "हिन्दी" },
];

// Recording formats in order of preference. Chrome/Edge/Firefox-on-desktop can record WebM, Firefox also Ogg,
// Safari (macOS and every iPhone browser) can only record MP4/AAC. The server decides the real type from the bytes.
const CANDIDATE_TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];

/** First recording format this browser supports; undefined lets the browser pick its own default. */
export function pickRecorderMime(isSupported: (type: string) => boolean): string | undefined {
  return CANDIDATE_TYPES.find((type) => isSupported(type));
}

/** File extension for the upload name. Only a label: the server never trusts it. */
export function extensionFor(mime: string): string {
  const type = mime.toLowerCase();
  if (type.includes("webm")) return "webm";
  if (type.includes("ogg")) return "ogg";
  if (type.includes("mp4") || type.includes("aac") || type.includes("m4a")) return "m4a";
  if (type.includes("wav")) return "wav";
  if (type.includes("mpeg") || type.includes("mp3")) return "mp3";
  return "webm";
}

/** 75 -> "1:15" */
export function formatClock(totalSeconds: number): string {
  const seconds = Math.max(0, Math.floor(totalSeconds));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function isVoiceLanguage(value: unknown): value is VoiceLanguage {
  return value === "auto" || value === "en" || value === "hi";
}

/** A friendly sentence for a failed getUserMedia / MediaRecorder call. */
export function micErrorMessage(error: unknown): string {
  const name = error instanceof DOMException ? error.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return "Microphone access is blocked. Allow it in your browser's site settings, or type your message instead.";
  }
  if (name === "NotFoundError" || name === "OverconstrainedError") {
    return "No microphone was found on this device. You can type your message instead.";
  }
  if (name === "NotReadableError" || name === "AbortError") {
    return "The microphone is being used by another app. Close it and try again.";
  }
  return "Could not start the microphone. You can type your message instead.";
}
