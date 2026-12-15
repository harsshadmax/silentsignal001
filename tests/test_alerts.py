"""State machine tests: replay sessions (synthetic, plus any recorded ones) through engine + state machine."""
import json

import pytest

from silentsignal.alerts import state_machine as sm
from silentsignal.alerts.escalation import EscalationChain
from silentsignal.config import settings
from silentsignal.fusion.engine import rule_engine
from silentsignal.sim.scripted import ScriptedPatient, session
from silentsignal.storage.db import Store
from tests.test_fusion import calm_baseline


def replay(frames, ack_at=None, engine=None):
    eng = engine or rule_engine("04", calm_baseline())
    m = sm.AlertStateMachine("04")
    events, states = [], []
    for i, f in enumerate(frames):
        events += m.step(eng.step(f))
        if ack_at is not None and i == ack_at:
            events += m.acknowledge(f["t"], by="test", channel="dashboard")
        states.append(m.state)
    return m, events, states


def types(events):
    return [e["type"] for e in events]


def test_central_alarm_stays_active_until_acknowledged():
    machine = sm.AlertStateMachine("04", outcome_based_calls=True)
    alert = machine._start_alert(100, None)[0]
    incident = alert["incident_id"]
    assert machine.activate_central_alarm(129, "old-incident", "deadline") is None
    assert not machine.snapshot(129)["central_alarm_active"]
    event = machine.activate_central_alarm(130, incident, "deadline")
    assert event["type"] == "central_alarm" and event["seconds_since_alert"] == 30
    assert machine.snapshot(130)["central_alarm_active"]
    assert machine.activate_central_alarm(131, incident, "calls_unacknowledged") is None
    assert machine.acknowledge(132)
    assert not machine.snapshot(132)["central_alarm_active"]
    assert machine.activate_central_alarm(133, incident, "calls_unacknowledged") is None


def test_dashboard_starts_only_one_mock_call_trial(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from silentsignal.server.app import create_app

    monkeypatch.setattr(settings, "db_path", tmp_path / "ward.db")
    monkeypatch.setattr(settings, "simulate", True)
    monkeypatch.setattr(settings, "mock_apis", True)
    monkeypatch.setattr(settings, "live_bed", "04")
    monkeypatch.setattr(settings, "bed04_call_escalation", True)
    monkeypatch.delenv("SIM_SESSION", raising=False)
    monkeypatch.delenv("SYNTHETIC_MODEL_PATH", raising=False)
    endpoint = "/api/beds/04/call-trial"
    with TestClient(create_app(start_loop=False, speak=False)) as client:
        monkeypatch.setattr(settings, "mock_apis", False)
        assert client.post(endpoint).status_code == 409
        monkeypatch.setattr(settings, "mock_apis", True)
        assert client.post(endpoint).status_code == 200
        assert client.post(endpoint).status_code == 409
        current = client.get("/api/beds/04").json()
        assert current["state"]["call_trial"]
        assert current["state"]["state"] == "ALERT"
        events = client.get("/api/events?bed=04").json()["events"]
        assert [event["headline"] for event in events if event["type"] == "alert"] == ["CALL TRIAL"]
        assert client.post("/api/beds/04/ack", json={"incident_id": current["state"]["incident_id"]}).status_code == 200


def test_local_dashboard_twilio_demo_dials_fixed_recipient_once(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from silentsignal.integrations.twilio import TwilioCalls
    from silentsignal.server.app import create_app

    for name, value in {
        "db_path": tmp_path / "ward.db", "simulate": True, "mock_apis": True,
        "live_bed": "04", "server_host": "127.0.0.1", "bed04_twilio_demo": False,
        "bed04_call_escalation": False, "twilio_account_sid": "AC" + "0" * 32,
        "twilio_auth_token": "mock-token", "twilio_trial_from": "+15550100001",
        "nurse_1_phone": "+15550100002", "nurse_2_phone": "",
    }.items():
        monkeypatch.setattr(settings, name, value)
    dialed = []

    def place_call(calls, target):
        dialed.append(calls.contacts[target])
        return "mock-call"

    monkeypatch.setattr(TwilioCalls, "start", place_call)
    monkeypatch.setattr(TwilioCalls, "status", lambda calls, sid: "ringing")
    endpoint = "/api/beds/04/twilio-demo"
    with TestClient(create_app(start_loop=False, speak=False), base_url="http://127.0.0.1") as client:
        assert client.post(endpoint, json={}).status_code == 409
        monkeypatch.setattr(settings, "bed04_twilio_demo", True)
        assert client.post(endpoint, json={}, headers={"Origin": "https://example.com"}).status_code == 403
        assert client.post(endpoint).status_code == 403
        assert client.get("/api/beds/04").json()["twilio_demo"]["recipient_ending"] == "0002"
        assert client.post(endpoint, json={"to": "+15550100003"}).json() == {"ok": True, "recipient_ending": "0002"}
        assert client.post(endpoint, json={}).status_code == 409
        assert dialed == ["+15550100002"]


def test_dashboard_elevenlabs_synthesizes_and_caches_only_the_preset_script(monkeypatch, tmp_path):
    import httpx
    from fastapi.testclient import TestClient

    from silentsignal.integrations import elevenlabs
    from silentsignal.server.app import create_app

    options = {
        "db_path": tmp_path / "demo.db", "audio_dir": tmp_path / "audio",
        "simulate": True, "mock_apis": True, "live_bed": "04", "server_host": "127.0.0.1",
        "bed04_elevenlabs_demo": True, "elevenlabs_api_key": "", "elevenlabs_voice_id": "demo-voice",
        "elevenlabs_tts_model": "",
    }
    for key, value in options.items():
        monkeypatch.setattr(settings, key, value)
    requests = []

    def synthesize(url, **kwargs):
        requests.append((url, kwargs))
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"ID3demo")

    monkeypatch.setattr(elevenlabs.httpx, "post", synthesize)
    route = "/api/beds/04/elevenlabs-voice"
    with TestClient(create_app(start_loop=False, speak=False), base_url="http://127.0.0.1") as client:
        assert client.post(route, json={"language": "ta"}).status_code == 409
        monkeypatch.setattr(settings, "elevenlabs_api_key", "demo-key")
        assert client.post(route, json={"language": "ta"}, headers={"Origin": "https://example.com"}).status_code == 403
        assert client.post(route, json={"language": "../"}).status_code == 422
        for _ in range(2):
            response = client.post(route, json={"language": "ta", "text": "must not be sent"})
            assert response.status_code == 200 and response.content == b"ID3demo"
            assert response.headers["content-type"] == "audio/mpeg"
        assert len(requests) == 1
        url, call = requests[0]
        assert url.endswith("/v1/text-to-speech/demo-voice")
        assert call["json"] == {"text": elevenlabs.DEMO_SCRIPTS["ta"], "model_id": "eleven_v3"}
        assert call["headers"]["xi-api-key"] == "demo-key"


def test_bedside_check_and_dropout_keep_one_incident(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from prepare_bed04_demo import main as prepare
    from silentsignal.server.app import S, create_app

    monkeypatch.setattr(settings, "simulate", True)
    monkeypatch.setattr(settings, "mock_apis", True)
    monkeypatch.setattr(settings, "live_bed", "04")
    monkeypatch.setattr(settings, "db_path", tmp_path / "ward.db")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    prepare()
    monkeypatch.setenv("SIM_SESSION", str(tmp_path / "demo" / "bed04.jsonl"))
    monkeypatch.delenv("SYNTHETIC_MODEL_PATH", raising=False)
    with TestClient(create_app(start_loop=False, speak=False)) as client:
        t = 1000
        while not S.ward.beds["04"].sm.buzzer and t < 1055:
            S.ward.tick(t)
            t += 1
        current = client.get("/api/beds/04").json()
        assert current["state"]["state"] == "ALERT"
        incident = current["state"]["incident_id"]
        ack_path = "/api/beds/04/ack"
        check_path = "/api/beds/04/bedside-check"
        check = {"incident_id": incident, "outcome": "concern_observed"}
        assert client.post(check_path, json=check).status_code == 409
        assert client.post(ack_path, json={"incident_id": "old-incident"}).status_code == 409
        monkeypatch.setattr("silentsignal.server.ward.time.time", lambda: t)
        assert client.post(ack_path, json={"incident_id": incident}).status_code == 200
        assert client.post(check_path, json=check).status_code == 200
        assert client.post(check_path, json=check).status_code == 200
        assert client.post(check_path, json={**check, "outcome": "no_concern_observed"}).status_code == 409
        for second in range(t, 1125):
            S.ward.tick(second)
        current = client.get("/api/beds/04").json()
        assert current["level"] == "no_signal"
        assert current["state"]["bedside_check"]["outcome"] == check["outcome"]
        assert S.ward.history[-1]["score"] is None
        events = client.get("/api/events?bed=04").json()["events"]
        incident_events = [event["type"] for event in events if event.get("incident_id") == incident]
        ordered = ["alert", "acknowledged", "bedside_check", "signal_lost"]
        assert all(incident_events.count(kind) == 1 for kind in ordered)
        assert sorted(ordered, key=incident_events.index) == ordered
        assert "recovered" not in incident_events
        for second in range(1125, 1192):
            S.ward.tick(second)
        events = client.get("/api/events?bed=04").json()["events"]
        assert any(event["type"] == "recovered" and event["t"] >= 1185 for event in events)
        S.ward.dispatcher.flush()


def test_calm_session_never_alerts():
    frames = session([("calm", 600, 0), ("talking", 120, 0), ("calm", 120, 0)], seed=11)
    _, events, states = replay(frames)
    assert "alert" not in types(events)
    assert sm.ALERT not in states


def test_strong_pain_alerts_within_20s_and_calls_nurse1():
    frames = session([("calm", 60, 0), ("strong", 60, 2)], seed=12)
    _, events, _ = replay(frames)
    alert = next(e for e in events if e["type"] == "alert")
    onset = frames[60]["t"]
    assert alert["t"] - onset <= 20
    esc = [e for e in events if e["type"] == "escalate"]
    assert esc[0]["target"] == "nurse_1" and esc[0]["t"] == alert["t"]
    assert alert["reasons"], "every alert carries reason tags"


def test_escalation_chain_timing_without_ack():
    frames = session([("calm", 60, 0), ("strong", 320, 2)], seed=13)
    m, events, _ = replay(frames)
    esc = [e for e in events if e["type"] == "escalate"]
    assert [e["target"] for e in esc] == ["nurse_1", "nurse_2", "guardian"]
    assert esc[1]["t"] - esc[0]["t"] == pytest.approx(settings.escalate_nurse2_s, abs=1)
    assert esc[2]["t"] - esc[0]["t"] == pytest.approx(settings.escalate_guardian_s, abs=1)
    assert m.state == sm.ESCALATED and m.buzzer


def test_ack_stops_chain_then_recovery_logs_eased():
    p = ScriptedPatient(calm_s=40, rise_s=60, ease_s=40, loop=False)
    eng, m = rule_engine("04", calm_baseline()), sm.AlertStateMachine("04")
    events, t0 = [], 1000.0
    for i in range(400):
        t = t0 + i
        events += m.step(eng.step(p.frame(t)))
        if m.state == sm.ALERT and m.alert_t is not None and t - m.alert_t >= 30 and m.ack_t is None:
            p.acknowledge(t)
            events += m.acknowledge(t, by="nurse_1", channel="phone")
    ty = types(events)
    assert "acknowledged" in ty and "recovery_start" in ty and "recovered" in ty
    assert [e["target"] for e in events if e["type"] == "escalate"] == ["nurse_1"]  # chain stopped
    rec = next(e for e in events if e["type"] == "recovered")
    assert rec["message"] == "Signals returned to baseline"
    ack = next(e for e in events if e["type"] == "acknowledged")
    assert ack["channel"] == "phone" and ack["response_s"] == pytest.approx(30, abs=1)
    assert m.state == sm.NORMAL
    assert ty.index("early_warning") < ty.index("alert")


def test_cooldown_blocks_realert_unless_worse():
    m = sm.AlertStateMachine("04")

    def res(t, score, level):
        return {"t": t, "score": score, "threshold": 0.45, "level": level, "reasons": ["x"], "trend": {}}

    t = 0.0
    for _ in range(20):
        m.step(res(t, 0.6, "discomfort")); t += 1
    assert m.state == sm.ALERT
    m.acknowledge(t)
    # still in discomfort: RECOVERY, but within the 5-min cooldown no re-alert at the same level
    for _ in range(60):
        m.step(res(t, 0.6, "discomfort")); t += 1
    assert m.state == sm.RECOVERY
    # worse level within cooldown -> re-alert
    evs = []
    for _ in range(10):
        evs += m.step(res(t, 0.95, "strong_pain")); t += 1
    assert "still_high" in types(evs) and m.state == sm.ALERT


def test_still_high_after_cooldown_realerts():
    m = sm.AlertStateMachine("04")
    res = lambda t: {"t": t, "score": 0.6, "threshold": 0.45, "level": "discomfort", "reasons": [], "trend": {}}  # noqa: E731
    t = 0.0
    for _ in range(20):
        m.step(res(t)); t += 1
    m.acknowledge(t)
    evs = []
    while t < 20 + settings.ack_cooldown_s + 30:
        evs += m.step(res(t)); t += 1
    assert "still_high" in types(evs)


def test_ack_ignored_when_not_alerting():
    m = sm.AlertStateMachine("04")
    assert m.acknowledge(0.0) == []


def test_escalation_chain_unit():
    c = EscalationChain(0.0)
    assert c.due(0) == ["nurse_1"]
    assert c.due(60) == []
    assert c.due(settings.escalate_nurse2_s) == ["nurse_2"]
    c.stop()
    assert c.due(10_000) == []


def test_store_logs_transitions(tmp_path):
    frames = session([("calm", 30, 0), ("strong", 40, 2)], seed=14)
    _, events, _ = replay(frames, ack_at=60)
    st = Store(tmp_path / "t.db")
    for e in events:
        st.add_event(e)
    got = st.events("04")
    assert [e["type"] for e in got] == types(events)
    assert all(isinstance(e["reasons"], list) for e in got)
    st.close()


@pytest.mark.skipif(not list(settings.sessions_dir.glob("*.jsonl")), reason="no recorded sessions yet")
def test_recorded_sessions_calm_stretches_do_not_alert():
    """Recorded data: every alert must have a discomfort label within 60 s of it."""
    for p in settings.sessions_dir.glob("*.jsonl"):
        frames = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
        _, events, _ = replay(frames, engine=rule_engine("04"))
        for e in events:
            if e["type"] == "alert":
                nearby = [f for f in frames if abs(f["t"] - e["t"]) <= 60]
                assert any(f.get("label") in (1, 2, "x") for f in nearby), f"{p.name}: alert at {e['t']} during calm"


def test_simulated_baselines_never_load_as_live(tmp_path):
    st = Store(tmp_path / "b.db")
    st.save_baseline("04", 1.0, '{"sim": true}', source="sim")
    assert st.latest_baseline("04") is None
    st.save_baseline("04", 2.0, '{"live": true}', source="live")
    assert st.latest_baseline("04") == '{"live": true}'
    st.close()
