const TARGET = { nurse_1: "Nurse 1", nurse_2: "Nurse 2", guardian: "Guardian" };

function time(t) {
  return new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function describe(e) {
  switch (e.type) {
    case "alert":
      return { tag: "ALERT", tone: "red", text: `${e.headline || "Discomfort"} · ${(e.reasons || []).join(", ")}` +
        (e.why ? ` (${e.why})` : "") };
    case "escalate":
      return { tag: "CALL", tone: "red", text: `Calling ${TARGET[e.target] || e.target}` +
        (e.seconds_since_alert != null ? ` · ${Math.round(e.seconds_since_alert)} s after alert`
          : e.minutes_since_alert ? ` · ${e.minutes_since_alert} min after alert` : "") + (e.mock ? " (mock)" : "") };
    case "acknowledged":
      return { tag: "ACK", tone: "blue", text: `Acknowledged by ${e.by} via ${e.channel}` +
        (e.response_s != null ? ` after ${Math.round(e.response_s)} s` : "") };
    case "central_alarm":
      return { tag: "CENTRAL ALARM", tone: "red",
               text: `No nurse acknowledgement after ${Math.round(e.seconds_since_alert)} s · bedside check required` };
    case "bedside_check":
      return { tag: "CHECK", tone: "blue", text: `Bedside check recorded by ${e.by} · ${e.outcome.replaceAll("_", " ")}` };
    case "signal_lost":
      return { tag: "NO SIGNAL", tone: "amber", text: "Unable to assess · face, sound and movement unavailable" };
    case "signal_restored":
      return { tag: "SIGNALS", tone: "blue", text: "Monitoring signals restored" };
    case "early_warning":
      return { tag: "EARLY", tone: "amber", text: `Early warning: ${e.message}` };
    case "watch":
      return { tag: "WATCH", tone: "amber", text: (e.reasons || []).join(", ") || "score in watch band" };
    case "normal":
      return { tag: "NORMAL", tone: "green", text: "Back to normal" };
    case "recovery_start":
      return { tag: "FOLLOW-UP", tone: "blue", text: "Monitoring signal changes after acknowledgement" };
    case "recovered":
      return { tag: "BASELINE", tone: "green", text: e.message };
    case "still_high":
      return { tag: "STILL HIGH", tone: "red", text: e.message };
    case "recovery_window_ended":
      return { tag: "RECOVERY", tone: "grey", text: e.message };
    case "calibrated":
      return { tag: "BASELINE", tone: "grey", text: `Personal baseline saved (${e.frames} s of calm)` };
    case "calibration_rejected":
      return { tag: "BASELINE", tone: "red", text: e.message };
    case "calibration_started":
      return { tag: "BASELINE", tone: "grey", text: "Calibrating personal baseline (2 min, keep the patient calm)" };
    case "action": {
      const mock = e.mock ? " (mock)" : "";
      const label = {
        nurse_reason: `Alert text (${e.service})`, spoken_alert: "Spoken alert on speaker", alert_message: "Telegram alert sent",
        call_nurse_1: "Phone call to Nurse 1", call_nurse_2: "Phone call to Nurse 2", call_guardian: "Phone call to Guardian",
        demo_call: "Twilio accepted a manual Bed 04 demo call",
        guardian_voice_note: "Guardian voice note sent", ack_message: "Telegram: acknowledged", recovery_message: "Telegram: eased",
      }[e.action] || (e.action?.startsWith("guardian_update") ? `Guardian update (${e.action.split("_").pop()}, ${e.service})` : e.action);
      return { tag: e.service?.toUpperCase() || "ACTION", tone: e.ok === false ? "red" : "ink",
               text: `${label}${mock}${e.call_outcome ? ` · ${e.call_outcome}` : ""}${e.text ? ` — “${e.text}”` : ""}${e.ok === false && e.message ? ` — ${e.message}` : ""}` };
    }
    default:
      return { tag: e.type?.toUpperCase(), tone: "grey", text: (e.reasons || []).join(", ") };
  }
}

export default function Timeline({ events, bed, allBeds }) {
  const shown = events
    .filter((e) => allBeds || e.bed === bed)
    .filter((e) => !allBeds || !["watch", "normal"].includes(e.type)) // keep the all-beds view readable
    .slice(-60)
    .reverse();
  return (
    <ol className="timeline">
      {shown.length === 0 && <li className="muted mono">No events yet.</li>}
      {shown.map((e) => {
        const d = describe(e);
        return (
          <li key={`${e.id}-${e.t}`} className={`ev ev-${d.tone}`}>
            <span className="ev-time mono">{time(e.t)}</span>
            <span className={`ev-tag mono tag-${d.tone}`}>{allBeds ? `${e.bed} · ` : ""}{d.tag}</span>
            <span className="ev-text">{d.text}</span>
          </li>
        );
      })}
    </ol>
  );
}
