"""FastAPI server: 1 Hz ward loop, WebSocket /ws, REST API, Pi endpoint, webhooks, dashboard.

    make run   (SIMULATE / MOCK_APIS from .env)
    make sim   (SIMULATE=1 MOCK_APIS=1: no camera, mic, Pi or API keys needed)
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from silentsignal.config import ROOT, settings
from silentsignal.integrations import elevenlabs, telegram
from silentsignal.integrations.twilio import LOCAL_HOSTS
from silentsignal.server.webhooks import make_router
from silentsignal.server.ws import Hub
from silentsignal.storage.db import Store

log = logging.getLogger("silentsignal")
WEB_DIST = ROOT / "web" / "dist"


class State:
    ward = None
    hub = Hub()
    store: Store | None = None
    poller = None
    loop_task: asyncio.Task | None = None


S = State()


class IncidentAction(BaseModel):
    incident_id: str = Field(min_length=1, max_length=64)
    by: str = Field(default="nurse (dashboard)", min_length=1, max_length=80)


class BedsideCheck(IncidentAction):
    outcome: Literal["concern_observed", "no_concern_observed", "unable_to_assess"]


class DemoVoiceRequest(BaseModel):
    language: Literal["en", "hi", "ta"]


def local_dashboard_json(request: Request) -> bool:
    origin = request.headers.get("origin")
    return (request.url.hostname in LOCAL_HOSTS
            and request.headers.get("content-type", "").split(";", 1)[0] == "application/json"
            and (origin is None or origin == str(request.base_url).rstrip("/")))


async def ward_loop() -> None:
    next_t = time.time()
    while True:
        next_t += 1.0
        try:
            await asyncio.to_thread(S.ward.tick, time.time())
        except Exception:
            log.exception("tick failed")
        await asyncio.sleep(max(0.0, next_t - time.time()))
        if time.time() - next_t > 3:  # fell far behind (laptop slept): resync
            next_t = time.time()


def create_app(start_loop: bool = True, speak: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from silentsignal.server.ward import Ward

        settings.ensure_dirs()
        S.store = Store(settings.db_path)
        S.hub = Hub()
        S.hub.bind(asyncio.get_running_loop())
        S.ward = Ward(S.store, S.hub.broadcast, speak=speak)
        S.ward.start()  # opens the camera on this (main) thread
        S.poller = telegram.AckPoller(
            lambda bed, who, incident: S.ward.acknowledge(bed, by=who, channel="telegram", incident_id=incident)
        ).start()
        if start_loop:
            S.loop_task = asyncio.create_task(ward_loop())
        log.info("ward ready: beds %s, live bed %s, simulate=%s, mock_apis=%s, model=%s",
                 list(S.ward.beds), S.ward.live_id, settings.simulate, settings.mock_apis,
                 S.ward.beds[S.ward.live_id].engine.model.kind)
        yield
        if S.loop_task:
            S.loop_task.cancel()
        S.poller.stop()
        S.ward.stop()
        await S.hub.stop()
        S.store.close()

    app = FastAPI(title="SilentSignal", lifespan=lifespan)
    app.include_router(make_router(lambda: S.ward))

    def ward():
        if S.ward is None:
            raise HTTPException(503, "starting")
        return S.ward

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "simulate": settings.simulate, "mock_apis": settings.mock_apis,
                "beds": list(S.ward.beds) if S.ward else []}

    @app.get("/api/beds")
    def beds() -> dict:
        w = ward()
        return {"beds": [w.summary(b) for b in w.beds], "live_bed": w.live_id}

    @app.get("/api/beds/{bed}")
    def bed_detail(bed: str) -> dict:
        w = ward()
        if bed not in w.beds:
            raise HTTPException(404, "no such bed")
        return w.detail(bed)

    @app.post("/api/beds/{bed}/ack")
    def ack(bed: str, body: IncidentAction) -> dict:
        if not ward().acknowledge(bed, by=body.by, channel="dashboard", incident_id=body.incident_id):
            raise HTTPException(409, "This alert is no longer waiting for acknowledgement.")
        return {"ok": True}

    @app.post("/api/beds/04/call-trial")
    def call_trial() -> dict:
        w = ward()
        if not w.can_run_call_trial("04"):
            raise HTTPException(409, "The call trial requires simulated Bed 04 with mock calls enabled.")
        if not w.start_call_trial("04"):
            raise HTTPException(409, "A Bed 04 incident is already active. Acknowledge it first.")
        return {"ok": True}

    @app.post("/api/beds/04/twilio-demo")
    def twilio_demo(request: Request) -> dict:
        if not local_dashboard_json(request):
            raise HTTPException(403, "This call can only start from the local SilentSignal dashboard.")
        result = ward().twilio_demo.start()
        if not result["ok"]:
            raise HTTPException(409, result["detail"])
        ward().log_twilio_demo()
        return result

    @app.post("/api/beds/04/elevenlabs-voice")
    def elevenlabs_voice(body: DemoVoiceRequest, request: Request):
        if not local_dashboard_json(request):
            raise HTTPException(403, "Voice generation is limited to the local SilentSignal dashboard.")
        if not elevenlabs.demo_voice_state()["ready"]:
            raise HTTPException(409, "Start with -ElevenLabsDemo and set the ElevenLabs key and voice ID in .env.")
        path = elevenlabs.demo_voice(body.language)
        if path is None:
            raise HTTPException(502, "ElevenLabs could not generate audio. Check the key, voice, model and usage limits.")
        return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})

    @app.post("/api/beds/{bed}/bedside-check")
    def bedside_check(bed: str, body: BedsideCheck) -> dict:
        if not ward().record_bedside_check(bed, body.incident_id, body.outcome, body.by):
            raise HTTPException(409, "This incident has changed or already has a different bedside check.")
        return {"ok": True}

    @app.post("/api/beds/{bed}/calibrate")
    def calibrate(bed: str) -> dict:
        return {"ok": ward().calibrate(bed)}

    @app.get("/api/events")
    def events(bed: str | None = None, since: float = 0, limit: int = 300) -> dict:
        return {"events": S.store.events(bed, since, limit)}

    @app.post("/api/summary")
    async def summary(hours: float = 12) -> dict:
        return await asyncio.to_thread(ward().shift_summary, hours)

    @app.post("/api/pulse")
    async def pulse(request: Request) -> dict:
        """Pi agent posts a pulse frame once per second; the reply is the bed status for OLED/buzzer."""
        body = await request.json()
        bed = str(body.get("bed") or settings.live_bed)
        w = ward()
        w.pulse.update(bed, body.get("pulse") or {k: v for k, v in body.items() if k != "bed"})
        return w.pi_status(bed)

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        w = ward()
        await sock.send_json({"type": "hello", "simulate": settings.simulate, "mock_apis": settings.mock_apis,
                              "live_bed": w.live_id, "beds": [w.summary(b) for b in w.beds],
                              "events": S.store.events(since=time.time() - 6 * 3600, limit=300),
                              "history": list(w.history)})
        S.hub.clients.add(sock)
        try:
            while True:
                await sock.receive_text()  # keepalive; commands go through REST
        except WebSocketDisconnect:
            pass
        finally:
            S.hub.clients.discard(sock)

    if WEB_DIST.exists():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            f = WEB_DIST / path
            if path and f.is_file():
                return FileResponse(f)
            return FileResponse(WEB_DIST / "index.html")
    else:
        @app.get("/", include_in_schema=False)
        def root():
            return JSONResponse({"ok": True, "hint": "dashboard not built: run `make web` (dev) or `make web-build`"})

    return app


app = create_app()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    log.info("starting server simulate=%s mock_apis=%s", settings.simulate, settings.mock_apis)
    uvicorn.run(app, host=settings.server_host, port=settings.server_port, log_level="warning")


if __name__ == "__main__":
    main()
