"""Turns state-machine events into actions: Gemini text, spoken alert, Telegram, phone calls.

Runs on one background worker so the 1 Hz loop never waits on the network, while events are
still handled in order (the nurse line is written before Nurse 1's call uses it).
Every action is reported through `on_action` so it is logged and shown on the timeline.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

from silentsignal.alerts.escalation import contact_for
from silentsignal.alerts.phone_chain import run_phone_chain
from silentsignal.config import settings
from silentsignal.integrations import elevenlabs, telegram
from silentsignal.integrations.gemini import GeminiWriter
from silentsignal.integrations.twilio import SimulatedCalls, TwilioCalls

log = logging.getLogger(__name__)

LEVEL_WORDS = {"strong_pain": "strong pain", "discomfort": "discomfort", "watch": "watch", "calm": "calm"}


class Dispatcher:
    def __init__(self, on_action: Callable[[str, dict], None] | None = None, speak: bool = True,
                 is_alert_active: Callable[[str, str], bool] | None = None, bed04_calls: bool = False):
        self.is_alert_active = is_alert_active
        self.gemini = GeminiWriter()
        self.on_action = on_action or (lambda bed, a: None)
        self.speak = speak
        self.nurse_text: dict[str, str] = {}
        self.guardian_contacted: dict[str, bool] = {}
        self.bed04_calls = bed04_calls
        self._phone_stop = threading.Event()
        self._phone_incident = None
        self._calls = (SimulatedCalls() if settings.mock_apis else TwilioCalls()) if bed04_calls else None
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="dispatcher", daemon=True)
        self._thread.start()

    # ---------- public ----------
    def handle(self, ev: dict) -> None:
        if self.bed04_calls and ev["bed"] == "04" and ev["type"] == "alert":
            self._start_phone_chain(ev)
        if ev["type"] in ("alert", "escalate", "acknowledged", "recovered"):
            self._q.put(ev)

    def stop(self) -> None:
        self._phone_stop.set()

    def _start_phone_chain(self, ev: dict) -> None:
        incident = ev["incident_id"]
        if self._phone_incident == incident or self._phone_stop.is_set():
            return
        self._phone_incident = incident

        def active():
            return self.is_alert_active("04", incident)

        def report(target, outcome):
            self._emit("04", service="twilio", action=f"call_{target}", incident_id=incident,
                       target=target, call_outcome=outcome, mock=settings.mock_apis)

        def exhausted():
            self._emit("04", action="phone_chain_exhausted", incident_id=incident)

        threading.Thread(target=run_phone_chain, args=(self._calls, active, report, self._phone_stop),
                         kwargs={"exhausted": exhausted},
                         name="bed04-phone-chain", daemon=True).start()

    def flush(self, timeout: float = 10.0) -> None:
        """Wait until queued events are handled (tests)."""
        end = time.time() + timeout
        while not self._q.empty() and time.time() < end:
            time.sleep(0.02)
        self._q.join()

    def shift_summary(self, events: list[dict]) -> dict:
        text, src = self.gemini.shift_summary(events)
        return {"text": text, "source": src}

    # ---------- worker ----------
    def _run(self) -> None:
        while True:
            ev = self._q.get()
            try:
                getattr(self, f"_on_{ev['type']}")(ev)
            except Exception:
                log.exception("dispatch failed for %s", ev.get("type"))
            finally:
                self._q.task_done()

    def _emit(self, bed: str, **action) -> None:
        action.setdefault("t", time.time())
        self.on_action(bed, action)

    def _on_alert(self, ev: dict) -> None:
        bed = ev["bed"]
        self.guardian_contacted[bed] = False
        text, src = self.gemini.nurse_reason(ev)
        self.nurse_text[bed] = text
        self._emit(bed, service="gemini" if src == "gemini" else "template", action="nurse_reason", ok=True, text=text)
        if self.speak:
            spoken = f"Attention. {text}"
            path = elevenlabs.tts(spoken, "en")
            elevenlabs.play(path, fallback_text=spoken)
            self._emit(bed, service="elevenlabs", action="spoken_alert", ok=True, audio=bool(path))
        r = telegram.send_alert(f"🔴 SilentSignal alert\n{text}\n{ev.get('headline', '')}", bed, ev.get("incident_id"))
        self._emit(bed, service="telegram", action="alert_message", ok=r.get("ok", r.get("mock", False)),
                   mock=r.get("mock", False))

    def _on_escalate(self, ev: dict) -> None:
        bed, target = ev["bed"], ev["target"]
        incident_id = ev.get("incident_id")
        if self.is_alert_active is not None and not self.is_alert_active(bed, incident_id):
            return
        reason = self.nurse_text.get(bed) or ", ".join(ev.get("reasons", [])[:3])
        dur = ev.get("duration_s") or int(time.time() - ev["t"]) or settings.alert_sustain_s
        vars_ = {"bed": bed, "reason": reason, "level": LEVEL_WORDS.get(ev.get("level"), ev.get("level") or ""),
                 "duration": f"{int(dur)} seconds", "confidence": ev.get("confidence") or "",
                 "callee": target.replace("_", " "), "incident_id": incident_id or ""}
        r = elevenlabs.outbound_call(contact_for(target), vars_)
        self._emit(bed, service="elevenlabs", action=f"call_{target}", ok=r.get("ok", r.get("mock", False)),
                   mock=r.get("mock", False), conversation_id=r.get("conversation_id"), incident_id=incident_id,
                   message=r.get("message") or r.get("why"))
        if target == "guardian":
            self.guardian_contacted[bed] = True
            self._guardian_note(ev)

    def _guardian_note(self, ev: dict) -> None:
        bed, lang = ev["bed"], settings.guardian_language
        text, src = self.gemini.guardian_update(ev, lang)
        path = elevenlabs.tts(text, lang)
        r = telegram.send_voice(path, text, chat_id=settings.guardian_telegram_chat_id or None)
        self._emit(bed, service="gemini" if src == "gemini" else "template", action=f"guardian_update_{lang}",
                   ok=True, text=text)
        self._emit(bed, service="telegram", action="guardian_voice_note", ok=r.get("ok", r.get("mock", False)),
                   mock=r.get("mock", False), audio=bool(path))

    def _on_acknowledged(self, ev: dict) -> None:
        rs = ev.get("response_s")
        msg = f"✅ Bed {ev['bed']} acknowledged by {ev.get('by')} via {ev.get('channel')}" + \
              (f" after {rs:.0f} s" if rs is not None else "")
        r = telegram.send_text(msg)
        self._emit(ev["bed"], service="telegram", action="ack_message", ok=r.get("ok", r.get("mock", False)),
                   mock=r.get("mock", False))

    def _on_recovered(self, ev: dict) -> None:
        r = telegram.send_text(f"🟢 Bed {ev['bed']}: {ev.get('message', 'pain eased')}")
        self._emit(ev["bed"], service="telegram", action="recovery_message", ok=r.get("ok", r.get("mock", False)),
                   mock=r.get("mock", False))
        if self.guardian_contacted.get(ev["bed"]):
            self._guardian_note(ev)
