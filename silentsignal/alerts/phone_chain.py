"""One sequential phone chain per Bed 04 incident."""
from __future__ import annotations

from time import monotonic

import httpx

from silentsignal.integrations.twilio import RING_SECONDS, TERMINAL

START_DELAY = 10
POLL_SECONDS = 0.5
ANSWERED_LIMIT = 90  # prevents voicemail or a stuck connection from blocking the next nurse indefinitely


def run_phone_chain(calls, active, report, stop, *, exhausted=None, clock=monotonic):
    """Wait after the alert, then move to the next contact as soon as a call fails or ends."""
    if stop.wait(START_DELAY) or not active():
        return
    for target in ("nurse_1", "nurse_2"):
        if stop.is_set() or not active():
            return
        sid = None
        status = "queued"
        try:
            report(target, "dialing")
            if stop.is_set() or not active():
                return
            sid = calls.start(target)
            deadline = clock() + RING_SECONDS
            answered = False
            while True:
                status = calls.status(sid)
                if not active() or stop.is_set():
                    if status not in TERMINAL:
                        calls.stop(sid, status)
                    return
                if status in TERMINAL:
                    report(target, status if status != "completed" else "ended without acknowledgement")
                    break
                if status == "in-progress" and not answered:
                    answered = True
                    deadline = clock() + ANSWERED_LIMIT
                    report(target, "connected, waiting for dashboard acknowledgement")
                remaining = deadline - clock()
                if remaining <= 0:
                    result = calls.stop(sid, status)
                    if result not in TERMINAL:
                        # An answer may race with cancel. Verify the state before calling anyone else.
                        status = result
                        if not answered and result == "in-progress":
                            continue
                        report(target, "could not confirm hangup; handoff stopped")
                        return
                    report(target, "unacknowledged call ended" if answered else "10-second ring window expired")
                    break
                stop.wait(min(remaining, POLL_SECONDS))
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if sid is None and 400 <= code < 500 and code not in {401, 403, 408, 429}:
                report(target, f"Twilio rejected the call (HTTP {code})")
                continue
            report(target, f"Twilio returned HTTP {code}; handoff stopped")
            return
        except (httpx.RequestError, KeyError, ValueError):
            if sid:
                try:
                    calls.stop(sid, status)
                except (httpx.HTTPError, KeyError, ValueError):
                    pass
            report(target, "call status could not be confirmed; handoff stopped")
            return
    if exhausted is not None and not stop.is_set() and active():
        exhausted()
