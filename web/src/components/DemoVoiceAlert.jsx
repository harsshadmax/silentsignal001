import { useCallback, useEffect, useRef, useState } from "react";

const VOICES = {
  en: "English · Brian",
  hi: "हिन्दी (Hindi) · Usha",
  ta: "தமிழ் (Tamil) · Jez",
};
const VOICE_ORDER = ["en", "hi", "ta"];

export default function DemoVoiceAlert({ incident, alerting, elevenlabs }) {
  const [voice, setVoice] = useState("en");
  const [enabled, setEnabled] = useState(false);
  const [status, setStatus] = useState("");
  const [playingAll, setPlayingAll] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [generated, setGenerated] = useState(null);
  const player = useRef(null);
  const lastIncident = useRef(null);
  const playback = useRef(0);
  const voiceIndex = useRef(null);

  useEffect(() => () => {
    if (generated) URL.revokeObjectURL(generated.url);
  }, [generated]);

  async function generateVoice() {
    setGenerating(true);
    setStatus("");
    try {
      const response = await fetch("/api/beds/04/elevenlabs-voice", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language: voice }),
      });
      if (!response.ok) {
        const result = await response.json();
        setStatus(result.detail || "ElevenLabs audio unavailable.");
        return;
      }
      setGenerated({ url: URL.createObjectURL(await response.blob()), language: voice });
      setStatus("ElevenLabs audio ready");
    } catch {
      setStatus("Unable to reach the voice service. The prerecorded clips are available.");
    } finally {
      setGenerating(false);
    }
  }

  const resetSequence = useCallback(() => {
    voiceIndex.current = null;
    setPlayingAll(false);
  }, []);

  const play = useCallback(async (language) => {
    const audio = player.current;
    const attempt = ++playback.current;
    audio.src = `/alert-voices/bed04-${language}.mp3`;
    try {
      await audio.play();
      if (attempt === playback.current) setStatus(`Voice playing · ${VOICES[language]}`);
    } catch (error) {
      if (attempt !== playback.current) return;
      resetSequence();
      setStatus(error.name === "NotAllowedError"
        ? "Browser blocked playback. Click Play voice or Play All Voices to try again."
        : "Voice clip unavailable. The check request is still visible on the dashboard.");
    }
  }, [resetSequence]);

  useEffect(() => {
    if (!enabled || !alerting || !incident || incident === lastIncident.current) return;
    lastIncident.current = incident;
    if (voiceIndex.current === null) void play(voice);
  }, [enabled, alerting, incident, play, voice]);

  function stop(message) {
    playback.current += 1;
    player.current.pause();
    resetSequence();
    setStatus(message);
  }

  function toggle() {
    if (enabled) {
      setEnabled(false);
      stop("Automatic voice alerts off");
      return;
    }
    if (alerting && incident) lastIncident.current = incident;
    setEnabled(true);
    void play(voice);
  }

  function playAll() {
    if (voiceIndex.current !== null) {
      stop("Voice sequence stopped");
      return;
    }
    voiceIndex.current = 0;
    setPlayingAll(true);
    void play(VOICE_ORDER[0]);
  }

  function onClipEnded() {
    if (voiceIndex.current === null) {
      setStatus("Voice clip finished");
      return;
    }
    const next = voiceIndex.current + 1;
    if (next === VOICE_ORDER.length) {
      resetSequence();
      setStatus("Played all three voices");
      return;
    }
    voiceIndex.current = next;
    void play(VOICE_ORDER[next]);
  }

  return (
    <section aria-label="Bed 04 voice alert">
      <div className="actions">
        <select className="btn" aria-label="Alert voice language" value={voice} disabled={playingAll || generating}
                onChange={(event) => setVoice(event.target.value)}>
          {Object.entries(VOICES).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
        </select>
        <button className="btn" onClick={toggle} disabled={playingAll && !enabled}>
          {enabled ? "Mute alerts" : "Enable voice and play"}
        </button>
        <button className="btn" onClick={() => void play(voice)} disabled={playingAll}>Play voice</button>
        <button className="btn" onClick={playAll}>{playingAll ? "Stop voice sequence" : "Play All Voices"}</button>
        {elevenlabs?.enabled && (
          <button className="btn" onClick={generateVoice} disabled={!elevenlabs.ready || generating}>
            {generating ? "Generating voice…" : "Generate with ElevenLabs"}
          </button>
        )}
      </div>
      <small>Bed 04 demo audio · ElevenLabs</small>
      {elevenlabs?.enabled && !elevenlabs.ready && <p>Set the ElevenLabs API key and voice ID in the local .env.</p>}
      {generated && <audio controls aria-label={`Generated ElevenLabs voice (${generated.language})`} src={generated.url} />}
      <div role="status">{status}</div>
      <audio ref={player} onEnded={onClipEnded} onError={() => {
        stop("Voice clip unavailable. The check request is still visible on the dashboard.");
      }} />
    </section>
  );
}
