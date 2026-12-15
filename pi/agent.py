"""SilentSignal bedside agent (Raspberry Pi 5).

* samples the Pulse Sensor (ADS1115 A0, 250 SPS) -> BPM, RMSSD, quality
* POSTs a pulse frame to the laptop once per second (http://LAPTOP/api/pulse)
* the reply carries the bed status: shown on the OLED, buzzer on while a nurse is being called
* reconnects automatically; runs under systemd (silentsignal-pi.service)

Config (environment or /home/pi/silentsignal-pi/.env):
  LAPTOP_URL=http://192.168.1.20:8000    BED=04
Flags: --fake (synthetic pulse, for testing without the sensor), --no-oled, --no-buzzer
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from buzzer import Alarm
from oled import Oled
from pulse import FS, PulseProcessor

log = logging.getLogger("silentsignal-pi")
HERE = Path(__file__).resolve().parent


def load_env() -> None:
    p = HERE / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.split(" #")[0].strip())


class FakeSampler:
    """Synthetic PPG (about 76 bpm, mild beat-to-beat variation) to test the agent without hardware."""

    def __init__(self, fs: int = FS, bpm: float = 76):
        self.fs, self.bpm = fs, bpm
        self.t = 0.0
        self.rng = random.Random(0)
        self.beats = [0.5]

    def read_block(self, seconds: float = 0.2):
        n = int(self.fs * seconds)
        while self.beats[-1] < self.t + seconds + 1.0:
            self.beats.append(self.beats[-1] + 60 / self.bpm * (1 + 0.03 * self.rng.gauss(0, 1)))
        self.beats = [b for b in self.beats if b > self.t - 1.0]
        ts = self.t + np.arange(n) / self.fs
        out = np.full(n, 1.65)
        for b in self.beats:
            out += 0.4 * np.exp(-((ts - b) ** 2) / (2 * 0.04 ** 2)) + 0.12 * np.exp(-((ts - b - 0.3) ** 2) / (2 * 0.05 ** 2))
        out += 0.01 * np.array([self.rng.gauss(0, 1) for _ in range(n)])
        self.t += n / self.fs
        time.sleep(seconds)
        return out, time.time()


def sampler_loop(sampler, proc: PulseProcessor, lock: threading.Lock, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            block, t = sampler.read_block(0.2)
            with lock:
                proc.push(block, t)
        except Exception as e:
            log.error("sensor read failed: %s", e)
            time.sleep(1)


def post(url: str, body: dict, timeout: float = 2.0) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def screen_lines(bed: str, status: dict | None, m: dict, link_ok: bool) -> tuple[list[str], bool]:
    hr = f"HR {m['bpm']:.0f}" if m.get("bpm") else "HR --"
    if not link_ok:
        return [f"BED {bed}  {hr}", "LAPTOP OFFLINE", "reconnecting...", f"pulse: {m['quality']}"], False
    st = status or {}
    level = st.get("level") or ""
    state = st.get("status") or ""
    alarm = bool(st.get("buzzer"))
    return [f"BED {bed}  {hr}", level[:21], state[:21],
            f"pulse: {m['quality']}" + (f" {m['rmssd_ms']:.0f}ms" if m.get("rmssd_ms") else "")], alarm


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake", action="store_true", help="synthetic pulse (no sensor)")
    ap.add_argument("--no-oled", action="store_true")
    ap.add_argument("--no-buzzer", action="store_true")
    ap.add_argument("--seconds", type=float, default=0, help="stop after N seconds (testing)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    laptop = os.getenv("LAPTOP_URL", "http://silentsignal-laptop.local:8000").rstrip("/")
    bed = os.getenv("BED", "04")
    url = f"{laptop}/api/pulse"

    if args.fake:
        sampler = FakeSampler()
    else:
        from pulse import Ads1115Sampler

        sampler = Ads1115Sampler()
    oled = Oled(enabled=not args.no_oled)
    alarm = Alarm(enabled=not args.no_buzzer)
    proc, lock, stop = PulseProcessor(), threading.Lock(), threading.Event()
    threading.Thread(target=sampler_loop, args=(sampler, proc, lock, stop), daemon=True).start()
    oled.show([f"BED {bed}", "SilentSignal", "starting...", laptop[-21:]])

    link_ok, fails, status = False, 0, None
    t0 = next_t = time.time()
    log.info("posting pulse for bed %s to %s", bed, url)
    try:
        while not (args.seconds and time.time() - t0 >= args.seconds):
            next_t += 1.0
            with lock:
                m = proc.metrics(time.time())
            try:
                status = post(url, {"bed": bed, "pulse": m})
                if not link_ok:
                    log.info("connected to laptop")
                link_ok, fails = True, 0
            except (urllib.error.URLError, OSError, ValueError) as e:
                fails += 1
                if link_ok or fails == 1:
                    log.warning("laptop unreachable (%s); retrying every second", e)
                link_ok = False
            lines, alarm_on = screen_lines(bed, status, m, link_ok)
            oled.show(lines, invert=alarm_on)
            alarm.set(alarm_on and link_ok)
            time.sleep(max(0.0, next_t - time.time()))
            if time.time() - next_t > 3:
                next_t = time.time()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        alarm.close()
        oled.clear()


if __name__ == "__main__":
    main()
