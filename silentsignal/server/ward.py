"""Ward runtime: one engine + state machine per bed, ticked once per second.

The live bed runs on the camera/mic (+ Pi pulse), or on the scripted demo patient / a recorded
session when SIMULATE=1. Other beds are simulated for the ward view and never call anyone.
"""
from __future__ import annotations

import collections
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

from silentsignal.alerts import state_machine as sm
from silentsignal.alerts.dispatcher import Dispatcher
from silentsignal.config import settings
from silentsignal.features.pulse_client import PulseClient
from silentsignal.fusion.baseline import Baseline
from silentsignal.fusion.engine import BedEngine
from silentsignal.fusion.features import base_values
from silentsignal.fusion.model import load_model
from silentsignal.integrations import elevenlabs
from silentsignal.integrations.twilio import TwilioDemo
from silentsignal.sim.scripted import ScriptedPatient, session
from silentsignal.sim.ward import simulated_beds
from silentsignal.storage.db import Store

log = logging.getLogger(__name__)

OLED_STATE = {sm.NORMAL: "MONITORING", sm.WATCH: "WATCHING", sm.ALERT: "NURSE CALLED",
              sm.ESCALATED: "ESCALATED", sm.ACKNOWLEDGED: "ACKNOWLEDGED", sm.RECOVERY: "RECOVERY"}


def synthetic_calm_baseline() -> Baseline:
    vals: dict[str, list[float]] = {}
    for f in session([("calm", 120, 0)], seed=42):
        for k, v in base_values(f).items():
            if v is not None:
                vals.setdefault(k, []).append(v)
    return Baseline.from_values(vals)


class Bed:
    def __init__(self, bed_id: str, source, engine: BedEngine, simulated: bool, live: bool, outcome_based_calls: bool = False):
        self.id, self.source, self.engine, self.simulated, self.live = bed_id, source, engine, simulated, live
        self.sm = sm.AlertStateMachine(bed_id, outcome_based_calls)
        self.result: dict | None = None
        self.lock = threading.RLock()


class Ward:
    def __init__(self, store: Store, broadcast: Callable[[dict], None], speak: bool = True):
        self.store = store
        self.broadcast = broadcast
        self.pulse = PulseClient()
        self.twilio_demo = TwilioDemo()
        self.beds: dict[str, Bed] = {}
        self.live_id = settings.live_bed
        if settings.bed04_call_escalation and (not settings.simulate or self.live_id != "04"):
            raise ValueError("BED04_CALL_ESCALATION requires SIMULATE=1 and LIVE_BED=04.")
        self.dispatcher = Dispatcher(on_action=self._on_action, speak=speak, is_alert_active=self.is_alert_active,
                                     bed04_calls=settings.bed04_call_escalation)
        self.live_source = None
        self._central_alarm_timer: threading.Timer | None = None
        self.started_t = time.time()
        # last 5 min of the live bed's score, so a freshly opened dashboard shows the chart at once
        self.history: collections.deque[dict] = collections.deque(maxlen=330)

    # ---------- setup ----------
    def start(self) -> None:
        model = load_model()
        bed_model = model
        live_bl = None
        if settings.simulate:
            sim_path = os.getenv("SIM_SESSION", "").strip()
            if sim_path:
                from silentsignal.sim.replay import ReplaySource

                src = ReplaySource(sim_path, bed=self.live_id, loop=os.getenv("SIM_SESSION_LOOP", "1") != "0")
                log.info("SIMULATE: replaying %s on bed %s", sim_path, self.live_id)
            else:
                src = ScriptedPatient(bed=self.live_id, calm_s=float(os.getenv("DEMO_CALM_S", "40")),
                                      rise_s=float(os.getenv("DEMO_RISE_S", "60")))
                log.info("SIMULATE: scripted demo patient on bed %s", self.live_id)
            live_bl = synthetic_calm_baseline()
            demo_model = os.getenv("SYNTHETIC_MODEL_PATH", "").strip()
            if demo_model:
                bed_model = load_model(Path(demo_model))
                if bed_model.kind == "rule":
                    raise RuntimeError(f"Could not load the requested synthetic demo model: {demo_model}")
        else:
            from silentsignal.capture.live import LiveSource

            src = LiveSource(bed=self.live_id, pulse=self.pulse).start()
            self.live_source = src
            stored = self.store.latest_baseline(self.live_id, source="live")
            live_bl = Baseline.from_json(stored) if stored else None
        eng = BedEngine(self.live_id, model=bed_model, baseline=live_bl)
        if live_bl is None:
            eng.start_calibration(time.time())  # calibrate on start when no stored baseline
        self.beds[self.live_id] = Bed(self.live_id, src, eng, simulated=settings.simulate, live=True,
                                     outcome_based_calls=settings.bed04_call_escalation)

        sim_bl = synthetic_calm_baseline()
        for bid, src in simulated_beds(self.live_id).items():
            self.beds[bid] = Bed(bid, src, BedEngine(bid, model=model, baseline=sim_bl), simulated=True, live=False)
        self.beds = dict(sorted(self.beds.items()))

    def stop(self) -> None:
        self.dispatcher.stop()
        bed = self.beds.get(self.live_id)
        if bed:
            with bed.lock:
                if self._central_alarm_timer:
                    self._central_alarm_timer.cancel()
                    self._central_alarm_timer = None
        if self.live_source is not None:
            self.live_source.stop()

    # ---------- per-second tick ----------
    def tick(self, t: float | None = None) -> dict:
        t = t or time.time()
        for bed in self.beds.values():
            with bed.lock:
                frame = bed.source.frame(t)
                if bed.live and not bed.simulated and self.pulse.online(bed.id, t):
                    frame["pulse"] = self.pulse.snapshot(bed.id, t)
                result = bed.engine.step(frame)
                bed.result = result
                cal = bed.engine.pop_calibration_result()
                if cal and cal["ok"]:
                    self.store.save_baseline(bed.id, t, bed.engine.baseline.to_json(),
                                             source="sim" if bed.simulated else "live")
                    self._event({"bed": bed.id, "t": t, "type": "calibrated", "from": bed.sm.state,
                                 "to": bed.sm.state, "reasons": [], "frames": cal["frames"]})
                elif cal:
                    self._event({"bed": bed.id, "t": t, "type": "calibration_rejected", "from": bed.sm.state,
                                 "to": bed.sm.state, "reasons": [], "message": cal["message"]})
                if bed.live:
                    self.store.add_frame(result)
                for ev in bed.sm.step(result):
                    self._event(ev, act=bed.live)
                self._sim_nurse(bed, t)
        lr = self.beds[self.live_id].result
        if lr:
            self.history.append({"t": t, "score": lr["score"] if lr["level"] != "no_signal" else None,
                                 "threshold": lr["threshold"],
                                 "rising": bool(lr["trend"].get("rising")), "state": self.beds[self.live_id].sm.state})
        msg = {"type": "tick", "t": t, "beds": [self.summary(b.id, t) for b in self.beds.values()],
               "live": self.detail(self.live_id, t)}
        self.broadcast(msg)
        return msg

    def _sim_nurse(self, bed: Bed, t: float) -> None:
        auto = not bed.sm.outcome_based_calls and getattr(bed.source, "auto_ack", False)
        if auto and bed.sm.state in (sm.ALERT, sm.ESCALATED) and bed.sm.alert_t and \
                t - bed.sm.alert_t >= getattr(bed.source, "ack_after_s", 60):
            self.acknowledge(bed.id, by="simulated nurse", channel="simulation", t=t)

    def _event(self, ev: dict, act: bool = False) -> None:
        ev = {k: v for k, v in ev.items() if k != "frame"}
        ev["simulated"] = self.beds[ev["bed"]].simulated if ev["bed"] in self.beds else False
        ev["id"] = self.store.add_event(ev)
        self.broadcast({"type": "event", "event": ev})
        if act:
            if ev["type"] == "alert" and self.beds[ev["bed"]].sm.outcome_based_calls:
                delay = max(0.0, ev["t"] + sm.CENTRAL_ALARM_DELAY_S - time.time())
                timer = threading.Timer(delay, self._activate_central_alarm,
                                        args=(ev["bed"], ev["incident_id"], "deadline"))
                timer.daemon = True
                self._central_alarm_timer = timer
                timer.start()
            self.dispatcher.handle(ev)

    def _activate_central_alarm(self, bed_id: str, incident_id: str, trigger: str) -> None:
        bed = self.beds[bed_id]
        with bed.lock:
            if self._central_alarm_timer is None:
                return
            event = bed.sm.activate_central_alarm(time.time(), incident_id, trigger)
            if event:
                self._central_alarm_timer.cancel()
                self._central_alarm_timer = None
                self._event(event)

    def _on_action(self, bed: str, action: dict) -> None:
        if action["action"] == "phone_chain_exhausted":
            self._activate_central_alarm(bed, action["incident_id"], "calls_unacknowledged")
            return
        if action.get("call_outcome") == "dialing":
            entry = self.beds[bed]
            with entry.lock:
                event = entry.sm.phone_attempt(action["t"], action["incident_id"], action["target"])
                if event:
                    self._event({**event, "mock": action["mock"]})
            return
        ev = {"bed": bed, "t": action.get("t", time.time()), "type": "action", "reasons": [], **action}
        ev["id"] = self.store.add_event(ev)
        self.broadcast({"type": "event", "event": ev})

    # ---------- commands ----------
    def can_run_call_trial(self, bed_id: str) -> bool:
        return (bed_id == "04" == self.live_id and settings.simulate and settings.mock_apis
                and settings.bed04_call_escalation)

    def start_call_trial(self, bed_id: str) -> bool:
        bed = self.beds[bed_id]
        with bed.lock:
            events = bed.sm.start_call_trial(time.time())
            for event in events:
                self._event(event, act=True)
            return bool(events)

    def log_twilio_demo(self) -> None:
        self._on_action("04", {"service": "twilio", "action": "demo_call", "ok": True})

    def is_alert_active(self, bed_id: str, incident_id: str) -> bool:
        bed = self.beds.get(bed_id)
        if bed is None:
            return False
        with bed.lock:
            return bed.sm.incident_id == incident_id and bed.sm.buzzer

    def acknowledge(self, bed_id: str, by: str = "nurse", channel: str = "dashboard", t: float | None = None,
                    incident_id: str | None = None) -> bool:
        bed = self.beds.get(bed_id)
        if not bed:
            return False
        t = t or time.time()
        with bed.lock:
            if incident_id is not None and incident_id != bed.sm.incident_id:
                return False
            evs = bed.sm.acknowledge(t, by=by, channel=channel)
            if evs:
                if bed.sm.outcome_based_calls and self._central_alarm_timer:
                    self._central_alarm_timer.cancel()
                    self._central_alarm_timer = None
                bed.source.acknowledge(t)
            for ev in evs:
                self._event(ev, act=bed.live)
        return bool(evs)

    def record_bedside_check(self, bed_id: str, incident_id: str, outcome: str, by: str) -> bool:
        bed = self.beds.get(bed_id)
        if bed is None:
            return False
        with bed.lock:
            state = bed.sm
            if incident_id != state.incident_id or state.ack_t is None:
                return False
            if state.bedside_check is not None:
                return state.bedside_check["outcome"] == outcome
            t = time.time()
            check = {"t": t, "outcome": outcome, "by": by}
            self._event({"bed": bed_id, "type": "bedside_check", "from": state.state, "to": state.state,
                         "incident_id": incident_id, **check})
            state.bedside_check = check
            return True

    def calibrate(self, bed_id: str) -> bool:
        bed = self.beds.get(bed_id)
        if not bed:
            return False
        with bed.lock:
            bed.engine.start_calibration(time.time())
        self._event({"bed": bed_id, "t": time.time(), "type": "calibration_started", "from": bed.sm.state,
                     "to": bed.sm.state, "reasons": []})
        return True

    def shift_summary(self, hours: float = 12) -> dict:
        evs = [e for e in self.store.events(since=time.time() - hours * 3600, limit=5000)
               if e["type"] in ("alert", "acknowledged", "bedside_check", "recovered", "still_high", "escalate")
               and not (e["bed"] in self.beds and self.beds[e["bed"]].simulated and not self.beds[e["bed"]].live)]
        out = self.dispatcher.shift_summary(evs)
        out["events"] = len(evs)
        return out

    # ---------- views ----------
    def summary(self, bed_id: str, t: float | None = None) -> dict:
        t = t or time.time()
        b = self.beds[bed_id]
        r = b.result or {}
        frame = r.get("frame", {})
        if b.live:  # heartbeat: Pi silent for > PI_TIMEOUT_S (in SIMULATE the scripted pulse stands in)
            pulse_offline = not settings.simulate and not self.pulse.online(bed_id, t)
        else:
            pulse_offline = bool((frame.get("pulse") or {}).get("offline"))
        return {"bed": bed_id, "live": b.live, "simulated": b.simulated, "state": b.sm.state,
                "level": r.get("level", "no_signal"), "score": r.get("score", 0.0), "headline": r.get("headline", ""),
                "reasons": r.get("reasons", [])[:3], "confidence": r.get("confidence"),
                "rising": bool((r.get("trend") or {}).get("rising")),
                "hr": (frame.get("pulse") or {}).get("bpm"), "pulse_offline": pulse_offline,
                "no_signal": r.get("level") == "no_signal"}

    def detail(self, bed_id: str, t: float | None = None) -> dict:
        t = t or time.time()
        b = self.beds[bed_id]
        r = dict(b.result or {})
        frame = r.pop("frame", {}) or {}
        face, sound, move, pulse = (frame.get(k) or {} for k in ("face", "sound", "movement", "pulse"))
        r["raw"] = {
            "pspi": face.get("pspi"), "brow_down": face.get("brow_down"), "eye_squint": face.get("eye_squint"),
            "nose_upper_lip": face.get("nose_upper_lip"), "groan": sound.get("groan"), "cry": sound.get("cry"),
            "scream": sound.get("scream"), "speech": sound.get("speech"), "loudness_db": sound.get("loudness_db"),
            "energy": move.get("energy"), "restless": move.get("restless"), "hand_to_torso": move.get("hand_to_torso"),
            "bpm": pulse.get("bpm"), "rmssd_ms": pulse.get("rmssd_ms"), "quality": pulse.get("quality"),
        }
        r["state"] = b.sm.snapshot(t)
        r["pulse_online"] = self.pulse.online(bed_id, t)
        r["simulate"] = settings.simulate
        r["mock_apis"] = settings.mock_apis
        r["call_trial_available"] = self.can_run_call_trial(bed_id)
        if bed_id == "04" and b.live and b.simulated:
            r["twilio_demo"] = self.twilio_demo.state()
            r["elevenlabs_demo"] = elevenlabs.demo_voice_state()
        src = b.source
        r["devices"] = getattr(src, "status", {"camera": "simulated", "mic": "simulated"})
        r["vision_fps"] = round(getattr(src, "vision_fps", 0.0), 1)
        r["preview"] = src.preview() if hasattr(src, "preview") else None
        if b.simulated and frame.get("demo"):
            r["demo"] = frame["demo"]
        return r

    def pi_status(self, bed_id: str) -> dict:
        b = self.beds.get(bed_id)
        if not b or not b.result:
            return {"bed": bed_id, "text": f"BED {bed_id} · STARTING", "buzzer": False}
        r = b.result
        hr = (r.get("frame", {}).get("pulse") or {}).get("bpm")
        state = OLED_STATE.get(b.sm.state, b.sm.state)
        if r.get("baseline", {}).get("calibrating"):
            state = "CALIBRATING"
        level = r.get("level", "").replace("_", " ").upper()
        return {"bed": bed_id, "state": b.sm.state, "level": level, "hr": hr, "status": state,
                "text": f"BED {bed_id} · HR {hr:.0f} · {level} · {state}" if hr else f"BED {bed_id} · {level} · {state}",
                "buzzer": b.sm.buzzer}
