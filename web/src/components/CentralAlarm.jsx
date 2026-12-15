import { useEffect, useRef, useState } from "react";

export default function CentralAlarm({ bed, active }) {
  const audio = useRef(null);
  const [enabled, setEnabled] = useState(false);

  async function enableSound() {
    try {
      audio.current ??= new AudioContext();
      await audio.current.resume();
      setEnabled(audio.current.state === "running");
    } catch {
      setEnabled(false);
    }
  }

  useEffect(() => {
    if (!active || !enabled) return;
    const context = audio.current;
    function beep() {
      const tone = context.createOscillator();
      const volume = context.createGain();
      tone.frequency.value = 880;
      volume.gain.value = 0.12;
      tone.connect(volume).connect(context.destination);
      tone.start();
      tone.stop(context.currentTime + 0.25);
    }
    beep();
    const timer = setInterval(beep, 1500);
    return () => clearInterval(timer);
  }, [active, enabled]);

  return (
    <section className={active ? "banner banner-red central-alarm" : "central-alarm"}>
      {active && (
        <div role="alert">
          <strong className="banner-main">CENTRAL ALARM · BED {bed}</strong>
          <div className="banner-sub">No nurse acknowledgement. Bedside check required.</div>
        </div>
      )}
      {!enabled && <button className="btn" onClick={enableSound}>Enable central alarm sound</button>}
    </section>
  );
}
