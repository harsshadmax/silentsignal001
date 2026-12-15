const STATE_TEXT = {
  NORMAL: "Monitoring",
  WATCH: "Watching",
  ALERT: "Check requested",
  ESCALATED: "Escalated",
  ACKNOWLEDGED: "Acknowledged",
  RECOVERY: "Recovery",
};

export function tone(b) {
  if (["ALERT", "ESCALATED"].includes(b.state)) return "red";
  if (b.level === "no_signal") return "grey";
  if (["ACKNOWLEDGED", "RECOVERY"].includes(b.state)) return "blue";
  if (b.state === "WATCH" || ["watch", "discomfort", "strong_pain"].includes(b.level) || b.rising) return "amber";
  return "green";
}

export default function WardGrid({ beds, liveBed, simulate }) {
  return (
    <section className="ward">
      <div className="section-head">
        <span className="label">WARD VIEW</span>
        <span className="label muted">{simulate ? `Bed ${liveBed} demo · simulated ward` : `Bed ${liveBed} live · others simulated`}</span>
      </div>
      <div className="ward-grid">
        {beds.map((b) => {
          const t = tone(b);
          return (
            <div key={b.bed} className={`tile tile-${t} ${b.live ? "tile-live" : ""}`}>
              <div className="tile-top">
                <span className="tile-bed">BED {b.bed}</span>
                <span className={b.live ? "chip chip-live" : "chip"}>{b.simulated ? (b.live ? "DEMO" : "SIM") : "LIVE"}</span>
              </div>
              <div className="tile-state">{b.level === "no_signal" ? "Unable to assess" : STATE_TEXT[b.state] || b.state}</div>
              <div className="tile-meta mono">
                <span>{b.hr ? `HR ${Math.round(b.hr)}` : "HR —"}</span>
                <span>SCORE {b.level === "no_signal" ? "—" : (b.score ?? 0).toFixed(2)}</span>
              </div>
              {b.pulse_offline && <div className="tile-warn mono">PULSE SENSOR OFFLINE</div>}
              {b.rising && !["ALERT", "ESCALATED"].includes(b.state) && <div className="tile-warn mono">EARLY WARNING · RISING</div>}
              {["ALERT", "ESCALATED"].includes(b.state) && b.headline && <div className="tile-reason mono">{b.headline}</div>}
            </div>
          );
        })}
      </div>
    </section>
  );
}
