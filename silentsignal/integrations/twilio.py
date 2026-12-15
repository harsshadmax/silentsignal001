"""Twilio outbound calls for the synthetic Bed 04 bilingual demo."""
from __future__ import annotations

import re
from threading import Lock
from urllib.parse import urlencode

import httpx

from silentsignal.config import settings

RING_SECONDS = 10
TERMINAL = {"busy", "no-answer", "failed", "canceled", "completed"}
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
MEDIA = ("https://cdn.jsdelivr.net/gh/harsshadmax/silentsignal001"
         "@b32eab4c974bbc56db8d80d232fb86bc6a5ac9cf/web/public/alert-voices/")
VOICE_URL = "https://twimlets.com/message?" + urlencode({
    "Message[0]": MEDIA + "bed04-en.mp3",
    "Message[1]": MEDIA + "bed04-ta.mp3",
})


class TwilioCalls:
    def __init__(self, *, single_recipient: bool = False):
        self.contacts = {"nurse_1": settings.nurse_1_phone}
        if not single_recipient:
            self.contacts["nurse_2"] = settings.nurse_2_phone
        self.sender = settings.twilio_trial_from
        sid = settings.twilio_account_sid
        numbers = [self.sender, *self.contacts.values()]
        if (not re.fullmatch(r"AC[0-9a-fA-F]{32}", sid) or not settings.twilio_auth_token
                or len(set(numbers)) != len(numbers)
                or not all(re.fullmatch(r"\+[1-9]\d{7,14}", number) for number in numbers)):
            raise ValueError("Set Twilio credentials, the trial sender and distinct verified recipient numbers.")
        self.auth = (sid, settings.twilio_auth_token)
        self.url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls"

    def start(self, target: str) -> str:
        response = httpx.post(self.url + ".json", auth=self.auth, timeout=3, data={
            "From": self.sender, "To": self.contacts[target], "Url": VOICE_URL,
            "Method": "GET", "Timeout": RING_SECONDS,
        })
        response.raise_for_status()
        return response.json()["sid"]

    def status(self, sid: str) -> str:
        response = httpx.get(f"{self.url}/{sid}.json", auth=self.auth, timeout=2)
        response.raise_for_status()
        return response.json()["status"]

    def stop(self, sid: str, status: str) -> str:
        response = httpx.post(f"{self.url}/{sid}.json", auth=self.auth, timeout=2,
                              data={"Status": "completed" if status == "in-progress" else "canceled"})
        if response.status_code == 400:
            # The call may have changed state between polling and cancellation.
            return self.status(sid)
        response.raise_for_status()
        return response.json()["status"]


class TwilioDemo:
    """A single, explicit demo call, separate from automatic alert escalation."""
    def __init__(self):
        self.lock = Lock()
        self.sid = None
        self.unconfirmed = False

    @staticmethod
    def available() -> bool:
        return (settings.simulate and settings.mock_apis and settings.live_bed == "04"
                and settings.bed04_twilio_demo and settings.server_host in LOCAL_HOSTS)

    def state(self) -> dict:
        try:
            calls = TwilioCalls(single_recipient=True) if self.available() else None
        except ValueError:
            calls = None
        return {"ready": calls is not None and not self.unconfirmed,
                "enabled": self.available(),
                "recipient_ending": calls.contacts["nurse_1"][-4:] if calls else None}

    def start(self) -> dict:
        if not self.available():
            return {"ok": False, "detail": "Start the local Bed 04 launcher with -TwilioDemo first."}
        with self.lock:
            if self.unconfirmed:
                return {"ok": False, "detail": "Check Twilio Voice Logs before restarting the demo. The last request could not be confirmed."}
            try:
                calls = TwilioCalls(single_recipient=True)
            except ValueError as error:
                return {"ok": False, "detail": str(error)}
            if self.sid:
                try:
                    if calls.status(self.sid) not in TERMINAL:
                        return {"ok": False, "detail": "The previous demo call is still active."}
                except (httpx.HTTPError, KeyError, ValueError):
                    return {"ok": False, "detail": "Could not confirm that the previous call ended. Check Twilio Voice Logs."}
            try:
                self.sid = calls.start("nurse_1")
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                if status < 500 and status != 408:
                    try:
                        code = error.response.json().get("code")
                    except ValueError:
                        code = None
                    suffix = f", code {code}" if isinstance(code, int) else ""
                    return {"ok": False, "detail": f"Twilio declined the request (HTTP {status}{suffix})."}
                self.unconfirmed = True
            except (httpx.RequestError, KeyError, ValueError):
                self.unconfirmed = True
            if self.unconfirmed:
                return {"ok": False, "detail": "Twilio did not confirm the request. Check Voice Logs before retrying."}
            return {"ok": True, "recipient_ending": calls.contacts["nurse_1"][-4:]}


class SimulatedCalls:
    """Both mock handsets ring and time out. No number or credentials are needed."""
    def start(self, target: str) -> str:
        return target

    def status(self, sid: str) -> str:
        return "ringing"

    def stop(self, sid: str, status: str) -> str:
        return "canceled"
