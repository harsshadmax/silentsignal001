"""Twilio outbound calls for the synthetic Bed 04 bilingual demo."""
from __future__ import annotations

import re
from urllib.parse import urlencode

import httpx

from silentsignal.config import settings

RING_SECONDS = 10
TERMINAL = {"busy", "no-answer", "failed", "canceled", "completed"}
MEDIA = ("https://cdn.jsdelivr.net/gh/harsshadmax/silentsignal001"
         "@b32eab4c974bbc56db8d80d232fb86bc6a5ac9cf/web/public/alert-voices/")
VOICE_URL = "https://twimlets.com/message?" + urlencode({
    "Message[0]": MEDIA + "bed04-en.mp3",
    "Message[1]": MEDIA + "bed04-ta.mp3",
})


class TwilioCalls:
    def __init__(self):
        self.contacts = {"nurse_1": settings.nurse_1_phone, "nurse_2": settings.nurse_2_phone}
        self.sender = settings.twilio_trial_from
        sid = settings.twilio_account_sid
        numbers = [self.sender, *self.contacts.values()]
        if (not re.fullmatch(r"AC[0-9a-fA-F]{32}", sid) or not settings.twilio_auth_token
                or len(set(numbers)) != len(numbers)
                or not all(re.fullmatch(r"\+[1-9]\d{7,14}", number) for number in numbers)):
            raise ValueError("Set Twilio credentials, the trial sender and two distinct verified nurse numbers.")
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


class SimulatedCalls:
    """Both mock handsets ring and time out. No number or credentials are needed."""
    def start(self, target: str) -> str:
        return target

    def status(self, sid: str) -> str:
        return "ringing"

    def stop(self, sid: str, status: str) -> str:
        return "canceled"
