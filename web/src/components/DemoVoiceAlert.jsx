import { useCallback, useEffect, useRef, useState } from "react";

const VOICES = {
  en: "English · Brian",
  hi: "हिन्दी (Hindi) · Usha",
  ta: "தமிழ் (Tamil) · Jez",
};

export default function DemoVoiceAlert({ incident, alerting }) {
  const [voice, setVoice] = useState("en");
  const [enabled, setEnabled] = useState(false);
  const [status, setStatus] = useState("");
  const player = useRef(null);
  const lastIncident = useRef(null);
  const playback = useRef(0);

  const play = useCallback(async (language) => {
    const audio = player.current;
    const attempt = ++playback.current;
    audio.src = `/alert-voices/bed04-${language}.mp3`;
    try {
      await audio.play();
      if (attempt === playback.current) setStatus(`Voice playing · ${VOICES[language]}`);
    } catch (error) {
      if (attempt !== playback.current) return;
      setStatus(error.name === "NotAllowedError"
        ? "Browser blocked automatic playback. Select Play voice."
        : "Voice clip unavailable. The check request is still visible on the dashboard.");
    }
  }, []);

  useEffect(() => {
    if (!enabled || !alerting || !incident || incident === lastIncident.current) return;
    lastIncident.current = incident;
    void play(voice);
  }, [enabled, alerting, incident, play, voice]);

  function toggle() {
    if (enabled) {
      setEnabled(false);
      playback.current += 1;
      player.current.pause();
      setStatus("Automatic voice alerts off");
      return;
    }
    if (alerting && incident) lastIncident.current = incident;
    setEnabled(true);
    void play(voice);
  }

  return (
    <section aria-label="Bed 04 voice alert">
      <div className="actions">
        <select className="btn" aria-label="Alert voice language" value={voice}
                onChange={(event) => setVoice(event.target.value)}>
          {Object.entries(VOICES).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
        </select>
        <button className="btn" onClick={toggle}>{enabled ? "Mute alerts" : "Enable voice and play"}</button>
        <button className="btn" onClick={() => void play(voice)}>Play voice</button>
      </div>
      <small>Bed 04 demo audio · ElevenLabs</small>
      <div role="status">{status}</div>
      <audio ref={player} onEnded={() => setStatus("Voice clip finished")} />
    </section>
  );
}
