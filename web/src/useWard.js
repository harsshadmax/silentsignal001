import { useEffect, useRef, useState } from "react";

const HISTORY_S = 300;
const MAX_EVENTS = 400;

/** Live ward state from the /ws WebSocket (auto-reconnects). */
export function useWard() {
  const [conn, setConn] = useState("connecting");
  const [mode, setMode] = useState({ simulate: false, mock_apis: false, live_bed: "04" });
  const [beds, setBeds] = useState([]);
  const [live, setLive] = useState(null);
  const [history, setHistory] = useState([]);
  const [events, setEvents] = useState([]);
  const [lastTick, setLastTick] = useState(0);
  const wsRef = useRef(null);

  useEffect(() => {
    let stop = false;
    let retry = null;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${location.host}/ws`);
      wsRef.current = ws;
      setConn("connecting");
      ws.onopen = () => setConn("live");
      ws.onclose = () => {
        setConn("offline");
        if (!stop) retry = setTimeout(connect, 1500);
      };
      ws.onerror = () => ws.close();
      ws.onmessage = (m) => {
        const msg = JSON.parse(m.data);
        if (msg.type === "hello") {
          setMode({ simulate: msg.simulate, mock_apis: msg.mock_apis, live_bed: msg.live_bed });
          setBeds(msg.beds);
          setEvents(msg.events || []);
          setHistory(msg.history || []); // server keeps the last 5 min, so a reload shows the chart at once
        } else if (msg.type === "tick") {
          setBeds(msg.beds);
          setLive(msg.live);
          setLastTick(msg.t);
          const L = msg.live;
          setHistory((h) => {
            const next = [...h, { t: msg.t, score: L.level === "no_signal" ? null : L.score, threshold: L.threshold, rising: !!L.trend?.rising,
                                  state: L.state?.state }];
            const cut = msg.t - HISTORY_S;
            return next.filter((p) => p.t >= cut);
          });
        } else if (msg.type === "event") {
          const event = msg.event;
          setEvents((e) => [...e, event].slice(-MAX_EVENTS));
          if (["central_alarm", "acknowledged"].includes(event.type)) {
            setLive((current) => current?.bed === event.bed && current.state?.incident_id === event.incident_id
              ? { ...current, state: { ...current.state, central_alarm_active: event.type === "central_alarm" } }
              : current);
          }
        }
      };
    };
    connect();
    const ping = setInterval(() => wsRef.current?.readyState === 1 && wsRef.current.send("ping"), 15000);
    return () => {
      stop = true;
      clearTimeout(retry);
      clearInterval(ping);
      wsRef.current?.close();
    };
  }, []);

  return { conn, mode, beds, live, history, events, lastTick };
}

export async function post(path, body) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  return r.json();
}
