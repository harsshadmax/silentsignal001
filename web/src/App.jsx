import { useEffect, useState } from "react";
import { useWard } from "./useWard.js";
import WardGrid from "./components/WardGrid.jsx";
import BedView from "./components/BedView.jsx";
import CentralAlarm from "./components/CentralAlarm.jsx";

function Clock() {
  const [now, setNow] = useState(new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);
  return <span className="mono">{now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span>;
}

export default function App() {
  const ward = useWard();
  const { conn, mode, beds, live } = ward;
  const alerting = beds.filter((b) => ["ALERT", "ESCALATED"].includes(b.state)).length;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <svg viewBox="0 0 32 32" width="26" height="26" aria-hidden>
            <rect width="32" height="32" rx="6" fill="#161614" />
            <path d="M5 17h6l3-8 4 15 3-7h6" stroke="#FF4D1F" strokeWidth="2.6" fill="none"
                  strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="brand-name">SilentSignal</span>
          <span className="label">WARD 3B · BEDSIDE MONITORING</span>
        </div>
        <div className="topbar-right">
          {mode.simulate && <span className="badge badge-sim">SIMULATION</span>}
          {mode.mock_apis && <span className="badge badge-mock">MOCK APIS</span>}
          {alerting > 0 && <span className="badge badge-alert">{alerting} ALERT{alerting > 1 ? "S" : ""}</span>}
          <span className={`conn conn-${conn}`}><i />{conn === "live" ? "CONNECTED" : conn.toUpperCase()}</span>
          <Clock />
        </div>
      </header>

      {live?.state?.outcome_based_calls && (
        <CentralAlarm bed={live.bed} active={live.state.central_alarm_active} />
      )}
      <WardGrid beds={beds} liveBed={mode.live_bed} simulate={mode.simulate} />

      {live ? (
        <BedView ward={ward} />
      ) : (
        <div className="panel empty">
          <span className="label">{conn === "live" ? "WAITING FOR FIRST FRAME…" : "CONNECTING TO SILENTSIGNAL SERVER…"}</span>
        </div>
      )}

      <footer className="foot label">
        {mode.simulate ? "Synthetic ward replay · no clinical validation" : "Prototype monitoring · staff assessment required"}
      </footer>
    </div>
  );
}
