"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, Mic, Square } from "lucide-react";
import { ApiError, transcribeAudio } from "../../lib/backend";
import {
  DEFAULT_LANGUAGE,
  LANGUAGE_OPTIONS,
  LANGUAGE_STORAGE_KEY,
  MAX_RECORD_SECONDS,
  MIN_AUDIO_BYTES,
  MIN_RECORD_MS,
  extensionFor,
  formatClock,
  isVoiceLanguage,
  micErrorMessage,
  pickRecorderMime,
  type VoiceLanguage,
} from "../../lib/voice";

type Phase = "idle" | "recording" | "transcribing";

/**
 * Microphone button for the chat box. Tap to record, tap again (or wait 60 s) to stop; the recording is
 * sent to the server, and the text comes back through `onTranscript` to be placed in the input box for the
 * user to read and edit. It is never sent automatically.
 */
export function VoiceButton({
  onTranscript,
  onNotice,
  onUnauthorized,
  disabled = false,
}: {
  onTranscript: (text: string) => void;
  onNotice: (message: string | null) => void;
  onUnauthorized: () => void;
  disabled?: boolean;
}) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [seconds, setSeconds] = useState(0);
  const [language, setLanguage] = useState<VoiceLanguage>(DEFAULT_LANGUAGE);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const startedAtRef = useRef(0);
  const discardRef = useRef(false);          // set when the page goes away: drop the recording instead of sending it
  const languageRef = useRef<VoiceLanguage>(DEFAULT_LANGUAGE);

  useEffect(() => {
    const saved = localStorage.getItem(LANGUAGE_STORAGE_KEY);
    if (isVoiceLanguage(saved)) {
      setLanguage(saved);
      languageRef.current = saved;
    }
  }, []);

  const releaseMic = useCallback(() => {
    if (timerRef.current) clearInterval(timerRef.current);
    timerRef.current = null;
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
  }, []);

  // Leaving the page while recording must switch the microphone off (the browser's red dot stays on otherwise).
  useEffect(() => {
    return () => {
      discardRef.current = true;
      if (recorderRef.current && recorderRef.current.state !== "inactive") recorderRef.current.stop();
      releaseMic();
    };
  }, [releaseMic]);

  const finish = useCallback(
    async (recording: Blob, tooShort: boolean) => {
      if (discardRef.current) return;
      if (tooShort || recording.size < MIN_AUDIO_BYTES) {
        setPhase("idle");
        onNotice("That was too short. Tap the microphone, speak, then tap the square to stop.");
        return;
      }
      setPhase("transcribing");
      onNotice("Turning your voice into text…");
      try {
        const hint = languageRef.current === "auto" ? undefined : languageRef.current;
        const result = await transcribeAudio(recording, `recording.${extensionFor(recording.type)}`, hint);
        if (discardRef.current) return;
        onNotice(null);
        onTranscript(result.text);
      } catch (err) {
        if (discardRef.current) return;
        const e = err as ApiError;
        if (e.status === 401) {
          onUnauthorized();
          return;
        }
        onNotice(e.detail || "Voice input failed. You can type your message instead.");
      } finally {
        if (!discardRef.current) setPhase("idle");
      }
    },
    [onNotice, onTranscript, onUnauthorized]
  );

  const stop = useCallback(() => {
    if (recorderRef.current && recorderRef.current.state !== "inactive") recorderRef.current.stop();
  }, []);

  const start = useCallback(async () => {
    onNotice(null);
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      onNotice("Voice input is not supported in this browser (or this page is not secure). You can type your message instead.");
      return;
    }

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      onNotice(micErrorMessage(err));
      return;
    }

    let recorder: MediaRecorder;
    try {
      const mimeType = pickRecorderMime((type) => MediaRecorder.isTypeSupported(type));
      recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
    } catch (err) {
      stream.getTracks().forEach((track) => track.stop());
      onNotice(micErrorMessage(err));
      return;
    }

    streamRef.current = stream;
    recorderRef.current = recorder;
    chunksRef.current = [];
    discardRef.current = false;

    recorder.ondataavailable = (event) => {
      if (event.data.size > 0) chunksRef.current.push(event.data);
    };
    recorder.onerror = () => {
      releaseMic();
      setPhase("idle");
      onNotice("Recording failed. You can type your message instead.");
    };
    recorder.onstop = () => {
      const elapsed = Date.now() - startedAtRef.current;
      releaseMic();
      const type = recorder.mimeType || chunksRef.current[0]?.type || "audio/webm";
      void finish(new Blob(chunksRef.current, { type }), elapsed < MIN_RECORD_MS);
    };

    startedAtRef.current = Date.now();
    setSeconds(0);
    recorder.start();
    setPhase("recording");

    timerRef.current = setInterval(() => {
      const elapsed = Math.floor((Date.now() - startedAtRef.current) / 1000);
      setSeconds(elapsed);
      if (elapsed >= MAX_RECORD_SECONDS) stop();
    }, 250);
  }, [finish, onNotice, releaseMic, stop]);

  const busy = phase === "transcribing";
  const recording = phase === "recording";

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
      {phase === "idle" && (
        <select
          value={language}
          onChange={(e) => {
            const value = e.target.value;
            if (!isVoiceLanguage(value)) return;
            setLanguage(value);
            languageRef.current = value;
            localStorage.setItem(LANGUAGE_STORAGE_KEY, value);
          }}
          title="Language you will speak. English also suits Hinglish said in English words; pick हिन्दी if you speak Hindi."
          aria-label="Voice language"
          style={{ height: 44, background: "#1A1D27", border: "1px solid #2E3248", borderRadius: 10, color: "#94A3B8", fontSize: 12, padding: "0 6px", colorScheme: "dark" }}
        >
          {LANGUAGE_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
        </select>
      )}

      <button
        type="button"
        onClick={recording ? stop : start}
        disabled={disabled || busy}
        title={recording ? "Stop recording" : "Speak instead of typing"}
        aria-label={recording ? "Stop recording" : "Start voice input"}
        style={{
          minWidth: 44,
          height: 44,
          padding: recording ? "0 12px" : 0,
          borderRadius: 10,
          border: recording ? "1px solid #EF4444" : "1px solid #2E3248",
          background: recording ? "rgba(239,68,68,0.12)" : "#1A1D27",
          color: recording ? "#EF4444" : "#94A3B8",
          cursor: disabled || busy ? "not-allowed" : "pointer",
          opacity: disabled ? 0.5 : 1,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          gap: 8,
          fontSize: 13,
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {busy ? (
          <Loader2 size={18} color="#6366F1" style={{ animation: "spin 1s linear infinite" }} />
        ) : recording ? (
          <>
            <Square size={14} fill="#EF4444" />
            {formatClock(seconds)} / {formatClock(MAX_RECORD_SECONDS)}
          </>
        ) : (
          <Mic size={18} />
        )}
      </button>
    </div>
  );
}
