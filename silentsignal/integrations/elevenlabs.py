"""ElevenLabs: outbound phone calls via the Agents + Twilio integration, and multilingual TTS.

Endpoints checked against elevenlabs.io/docs on 2026-12-13:
  POST /v1/convai/twilio/outbound-call  {agent_id, agent_phone_number_id, to_number,
        conversation_initiation_client_data: {dynamic_variables: {...}}}
        -> {success, message, conversation_id, callSid}
  POST /v1/text-to-speech/{voice_id}?output_format=mp3_44100_128  {text, model_id}
        The dashboard voice demo defaults to eleven_v3 for Tamil support.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import httpx

from silentsignal.config import settings
from silentsignal.integrations import mocks

log = logging.getLogger(__name__)

API = "https://api.elevenlabs.io"
DEMO_SCRIPTS = {
    "en": "SilentSignal demo. Bed four is requesting a bedside check. Please acknowledge the alert on the dashboard.",
    "hi": "साइलेंट सिग्नल डेमो। बेड नंबर चार पर मरीज़ को देखने का अनुरोध है। कृपया डैशबोर्ड पर अलर्ट स्वीकार करें।",
    "ta": "சைலன்ட் சிக்னல் செயல்விளக்கம். படுக்கை எண் நான்கில் உள்ளவரை நேரில் சென்று பாருங்கள். கண்காணிப்புத் திரையில் எச்சரிக்கையை உறுதிப்படுத்துங்கள்.",
}
_demo_lock = Lock()


def demo_voice_state() -> dict:
    enabled = (settings.simulate and settings.live_bed == "04" and settings.bed04_elevenlabs_demo
               and settings.server_host in {"127.0.0.1", "::1", "localhost"})
    return {"enabled": enabled, "ready": enabled and bool(settings.elevenlabs_api_key and settings.elevenlabs_voice_id)}


def demo_voice(language: str) -> Path | None:
    if not demo_voice_state()["ready"]:
        return None
    with _demo_lock:
        return tts(DEMO_SCRIPTS[language], language, demo=True)


def _live() -> bool:
    return not settings.mock_apis and bool(settings.elevenlabs_api_key)


def _headers() -> dict:
    return {"xi-api-key": settings.elevenlabs_api_key, "Content-Type": "application/json"}


def outbound_call(to_number: str, dynamic_vars: dict) -> dict:
    """Ring a nurse/guardian; the agent reads the alert and waits for 'acknowledged'."""
    dv = {k: str(v) for k, v in dynamic_vars.items()}
    if not _live() or not to_number:
        why = "mock" if settings.mock_apis else ("no phone number" if not to_number else "no API key")
        return mocks.record("elevenlabs", "outbound_call", to=_mask(to_number), vars=dv, why=why)
    body = {
        "agent_id": settings.elevenlabs_agent_id,
        "agent_phone_number_id": settings.elevenlabs_phone_number_id,
        "to_number": to_number,
        "conversation_initiation_client_data": {"dynamic_variables": dv},
    }
    try:
        r = httpx.post(f"{API}/v1/convai/twilio/outbound-call", json=body, headers=_headers(), timeout=15)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"text": r.text}
        ok = r.status_code == 200 and data.get("success", False)
        log.info("outbound call to %s: %s %s", _mask(to_number), r.status_code, data.get("message"))
        return {"service": "elevenlabs", "action": "outbound_call", "ok": ok, "status": r.status_code,
                "conversation_id": data.get("conversation_id"), "call_sid": data.get("callSid"),
                "message": data.get("message") or data.get("detail")}
    except Exception as e:
        log.error("outbound call failed: %s", e)
        return {"service": "elevenlabs", "action": "outbound_call", "ok": False, "error": str(e)}


def tts(text: str, language: str = "en", *, demo: bool = False) -> Path | None:
    """Text -> mp3 in data/audio (cached by text, so a demo can run on pre-generated audio)."""
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    model = settings.elevenlabs_tts_model or ("eleven_v3" if demo else "eleven_multilingual_v2")
    key = hashlib.sha1(f"{settings.elevenlabs_voice_id}|{model}|{text}".encode()).hexdigest()[:16]
    path = settings.audio_dir / f"{language}_{key}.mp3"
    if path.exists():
        return path
    if not (_live() or demo and demo_voice_state()["ready"]) or not settings.elevenlabs_voice_id:
        mocks.record("elevenlabs", "tts", language=language, chars=len(text))
        return None
    try:
        r = httpx.post(f"{API}/v1/text-to-speech/{settings.elevenlabs_voice_id}",
                       params={"output_format": "mp3_44100_128"},
                       json={"text": text, "model_id": model}, headers=_headers(), timeout=20)
        if r.status_code != 200:
            log.error("ElevenLabs speech synthesis failed (HTTP %s)", r.status_code)
            return None
        if not r.content or not r.headers.get("content-type", "").startswith("audio/"):
            return None
        temp_path = None
        try:
            with NamedTemporaryFile(dir=settings.audio_dir, delete=False) as stage:
                temp_path = Path(stage.name)
                stage.write(r.content)
            temp_path.replace(path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        return path
    except Exception as e:
        log.error("ElevenLabs speech synthesis failed (%s)", type(e).__name__)
        return None


def play(path: Path | None, fallback_text: str = "") -> None:
    """Play on the laptop speaker without blocking. Falls back to the macOS `say` voice offline."""
    try:
        if path and shutil.which("afplay"):
            subprocess.Popen(["afplay", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif path and shutil.which("ffplay"):
            subprocess.Popen(["ffplay", "-nodisp", "-autoexit", str(path)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        elif fallback_text and shutil.which("say") and os.getenv("SPEAK_FALLBACK", "1") == "1":
            subprocess.Popen(["say", fallback_text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        log.warning("audio playback failed: %s", e)


def _mask(num: str) -> str:
    return (num[:3] + "…" + num[-2:]) if num and len(num) > 6 else (num or "")
