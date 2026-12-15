import { useState } from "react";
import { post } from "../useWard.js";
import SignalBars from "./SignalBars.jsx";
import ScoreChart from "./ScoreChart.jsx";
import FaceMesh from "./FaceMesh.jsx";
import Timeline from "./Timeline.jsx";
import DemoVoiceAlert from "./DemoVoiceAlert.jsx";

const LEVEL = { calm: "CALM", watch: "WATCH", discomfort: "DISCOMFORT CUES", strong_pain: "STRONG CUES", no_signal: "UNABLE TO ASSESS" };
const CHAIN = [["nurse_1", "NURSE 1", "0 min"], ["nurse_2", "NURSE 2", "2 min"], ["guardian", "GUARDIAN", "4 min"]];
const PHONE_CHAIN = [["nurse_1", "NURSE 1", "10 s after alert"], ["nurse_2", "NURSE 2", "After missed or unacknowledged call"]];
const CHECK_OUTCOMES = {
  concern_observed: "Concern observed",
  no_concern_observed: "No concern observed",
  unable_to_assess: "Unable to assess at bedside",
};

function Banner({ live }) {
  const st = live.state?.state;
  const head = live.headline;
  if (st === "ALERT" || st === "ESCALATED") {
    if (live.state.call_trial) {
      return (
        <div className="banner banner-red">
          <span className="banner-main">CALL TRIAL IN PROGRESS</span>
          <span className="banner-sub mono">Simulated nurse calls</span>
        </div>
      );
    }
    const alertHead = head || (live.state?.alert_reasons || []).slice(0, 3).join(" + ").toUpperCase();
    return (
      <div className="banner banner-red">
        <span className="banner-main">{st === "ESCALATED" ? "ESCALATED" : "CHECK REQUESTED"} · {alertHead || "DISCOMFORT"}</span>
        <span className="banner-sub mono">{live.level === "no_signal" ? "Unable to assess · signals unavailable" : `confidence ${live.confidence} · ${LEVEL[live.level]}`}</span>
      </div>
    );
  }
  if (live.level === "no_signal") {
    return (
      <div className="banner banner-grey" role="status">
        <span className="banner-main">UNABLE TO ASSESS</span>
        <span className="banner-sub mono">Face, sound and movement signals unavailable</span>
      </div>
    );
  }
  if (st === "ACKNOWLEDGED" || st === "RECOVERY") {
    return (
      <div className="banner banner-blue">
        <span className="banner-main">{st === "ACKNOWLEDGED" ? "ACKNOWLEDGED" : "FOLLOW-UP MONITORING"}</span>
        <span className="banner-sub mono">{LEVEL[live.level]} · score {live.score.toFixed(2)}</span>
      </div>
    );
  }
  const amber = st === "WATCH" || live.trend?.rising || ["watch", "discomfort", "strong_pain"].includes(live.level);
  return (
    <div className={`banner ${amber ? "banner-amber" : "banner-green"}`}>
      <span className="banner-main">{st === "WATCH" && live.level === "calm" ? "WATCH" : LEVEL[live.level]}{head ? ` · ${head}` : ""}</span>
      <span className="banner-sub mono">monitoring · confidence {live.confidence}</span>
    </div>
  );
}

function Escalation({ state }) {
  const contacted = new Set(state?.contacted || []);
  const active = ["ALERT", "ESCALATED"].includes(state?.state);
  const acked = ["ACKNOWLEDGED", "RECOVERY"].includes(state?.state) || (!active && state?.ack_t);
  return (
    <div className="chain">
      {(state?.outcome_based_calls ? PHONE_CHAIN : CHAIN).map(([k, name, at]) => (
        <div key={k} className={`chain-step ${contacted.has(k) ? (acked ? "done" : "on") : ""}`}>
          <span className="label">{name}</span>
          <span className="mono chain-at">{contacted.has(k)
            ? (acked ? "called · stopped" : state?.outcome_based_calls ? "call attempted" : "calling")
            : state?.outcome_based_calls ? at : `at ${at}`}</span>
        </div>
      ))}
    </div>
  );
}

export default function BedView({ ward }) {
  const { live, history, events, lastTick } = ward;
  const [busy, setBusy] = useState("");
  const [summary, setSummary] = useState(null);
  const [allBeds, setAllBeds] = useState(false);
  const [outcome, setOutcome] = useState("");
  const [error, setError] = useState("");
  const [confirmTwilio, setConfirmTwilio] = useState(false);
  const [twilioNotice, setTwilioNotice] = useState("");
  const bed = live.bed;
  const st = live.state?.state;
  const canAck = st === "ALERT" || st === "ESCALATED";
  const incident = live.state?.incident_id;
  const check = live.state?.bedside_check;
  const bl = live.baseline || {};
  const twilio = live.twilio_demo;

  const act = async (name, fn) => {
    setBusy(name);
    setError("");
    try {
      const result = await fn();
      if (result?.detail || result?.ok === false) {
        setError(typeof result.detail === "string" ? result.detail : "Unable to complete this action.");
      }
    } catch {
      setError("Unable to reach the server. Try again when connected.");
    } finally {
      setBusy("");
    }
  };

  return (
    <main className="bed">
      <div className="section-head">
          <span className="label">BED {bed} · {live.simulate ? "SIMULATION" : "LIVE"}</span>
        <span className="label muted">
          model {live.model} · threshold {live.threshold.toFixed(2)} ·{" "}
          {bl.calibrating ? `calibrating ${Math.round(bl.progress * 100)}%` : bl.calibrated ? "personal baseline" : "default baseline"}
          {live.vision_fps ? ` · vision ${live.vision_fps} fps` : ""}
        </span>
      </div>

      <Banner live={live} />

      {live.trend?.rising && !canAck && live.level !== "no_signal" && (
        <div className="early mono">
          ▲ EARLY WARNING · discomfort rising, may cross the alert threshold in ~{Math.max(1, Math.round(live.trend.eta_min))} min
          <span className="muted"> (an early warning, not a certainty)</span>
        </div>
      )}

      <div className="bed-grid">
        <section className="panel">
          <div className="panel-head label">SIGNALS</div>
          <SignalBars live={live} />
          <div className="reasons">
            <span className="label">REASONS</span>
            {(live.reasons || []).length === 0 ? (
              <span className="muted mono">none</span>
            ) : (
              live.reasons.map((r) => <span key={r} className="reason mono">{r}</span>)
            )}
          </div>
        </section>

        <section className="panel">
          <div className="panel-head label">DISCOMFORT · LAST 5 MIN</div>
          <ScoreChart history={history} threshold={live.threshold} now={lastTick} />
          <div className="actions">
            {live.call_trial_available && (
              <button className="btn" disabled={canAck || busy === "trial"}
                      onClick={() => act("trial", () => post("/api/beds/04/call-trial"))}>
                {busy === "trial" ? "Starting…" : "Start Call Trial"}
              </button>
            )}
            {twilio && (
              <button className="btn" disabled={busy === "twilio" || confirmTwilio}
                      onClick={() => {
                        setTwilioNotice("");
                        setConfirmTwilio(true);
                      }}>
                Start Twilio Demo Call
              </button>
            )}
            <button className="btn btn-primary" disabled={!canAck || busy === "ack"}
                    onClick={() => act("ack", () => post(`/api/beds/${bed}/ack`, { incident_id: incident }))}>
              ACKNOWLEDGE
            </button>
            <button className="btn" disabled={bl.calibrating || busy === "cal"}
                    onClick={() => act("cal", () => post(`/api/beds/${bed}/calibrate`))}>
              {bl.calibrating ? `CALIBRATING ${Math.round(bl.progress * 100)}%` : "CALIBRATE"}
            </button>
            <button className="btn" disabled={busy === "sum"}
                    onClick={() => act("sum", async () => setSummary(await post("/api/summary")))}>
              {busy === "sum" ? "WRITING…" : "GENERATE SHIFT SUMMARY"}
            </button>
          </div>
          {incident && live.state.ack_t != null && (
            <div className="actions">
              {check ? (
                <span role="status">Bedside check recorded · {CHECK_OUTCOMES[check.outcome]}</span>
              ) : (
                <>
                  <select className="btn" aria-label="Bedside check outcome" value={outcome}
                          onChange={(event) => setOutcome(event.target.value)}>
                    <option value="">Select bedside check outcome</option>
                    {Object.entries(CHECK_OUTCOMES).map(([value, label]) => (
                      <option key={value} value={value}>{label}</option>
                    ))}
                  </select>
                  <button className="btn" disabled={!outcome || busy === "check"}
                          onClick={() => act("check", async () => {
                            const result = await post(`/api/beds/${bed}/bedside-check`, { incident_id: incident, outcome });
                            if (result.ok) setOutcome("");
                            return result;
                          })}>
                    RECORD BEDSIDE CHECK
                  </button>
                </>
              )}
            </div>
          )}
          {confirmTwilio && (
            <div className="actions">
              <span>{twilio?.ready
                ? `Place one real call to the phone ending in ${twilio.recipient_ending}. Audio plays in English, then Tamil.`
                : twilio?.enabled
                  ? "Check the local Twilio settings and any pending call in Voice Logs."
                  : "Launch Bed 04 with -TwilioDemo to enable real calls from this button."}</span>
              {twilio?.ready && (
                <button className="btn btn-primary" onClick={() => {
                  setConfirmTwilio(false);
                  act("twilio", async () => {
                    const result = await post("/api/beds/04/twilio-demo", {});
                    if (result.ok) setTwilioNotice(`Twilio accepted the call to the phone ending in ${result.recipient_ending}.`);
                    return result;
                  });
                }}>Place one call</button>
              )}
              <button className="btn" onClick={() => setConfirmTwilio(false)}>Cancel</button>
            </div>
          )}
          {twilioNotice && <p role="status">{twilioNotice}</p>}
          {error && <p role="alert">{error}</p>}
          {live.simulate && live.mock_apis && bed === "04" && (
            <DemoVoiceAlert incident={incident} alerting={canAck} elevenlabs={live.elevenlabs_demo} />
          )}
          <Escalation state={live.state} />
        </section>

        <section className="panel">
          <div className="panel-head label">PATIENT VIEW</div>
          <FaceMesh points={live.preview} simulate={live.simulate} devices={live.devices} demo={live.demo} raw={live.raw} />
        </section>
      </div>

      {summary && (
        <section className="panel summary">
          <div className="panel-head">
            <span className="label">SHIFT SUMMARY · {summary.source === "gemini" ? "WRITTEN BY GEMINI" : "TEMPLATE"}</span>
            <button className="btn btn-small" onClick={() => setSummary(null)}>CLOSE</button>
          </div>
          <pre className="summary-text">{summary.text}</pre>
        </section>
      )}

      <section className="panel">
        <div className="panel-head">
          <span className="label">EVENT TIMELINE</span>
          <label className="toggle label">
            <input type="checkbox" checked={allBeds} onChange={(e) => setAllBeds(e.target.checked)} /> ALL BEDS
          </label>
        </div>
        <Timeline events={events} bed={bed} allBeds={allBeds} />
      </section>
    </main>
  );
}
