"""Telemetry simulator for the Smart Classroom digital twin.

Publishes simulated sensor readings to the MQTT broker and listens for
commands coming back from the twin (two-way link).

Topics published:
  campus/b1/f2/{roomId}/env         room sensors (temperature, humidity, co2, occupancy)
  campus/b1/f2/hvac/{acId}/status   AC unit state + power meter + supply air probe
  campus/b1/outdoor/weather         outdoor conditions (external data source)

Topics subscribed:
  campus/cmd/{acId}                 {"mode": "on"|"off", "setpoint": 22, "fanSpeed": "low|med|high"}
  campus/sim/scenario               {"name": "ac_fault"|"door_open"|"crowd", "target": "...", "active": true, "value": 45}
"""
import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import paho.mqtt.client as mqtt

from model import SiteModel, hhmm_to_min, sensor_id

BASE = "campus/b1/f2"
CONFIG_PATH = Path(os.getenv("SITE_CONFIG", Path(__file__).resolve().parent.parent / "config" / "site.json"))


class Simulator:
    def __init__(self, args):
        self.args = args
        self.site = json.loads(CONFIG_PATH.read_text())
        # warm start: run the building quietly from 06:00 so the first readings are realistic
        self.model = SiteModel(self.site, start_minute=6 * 60, seed=args.seed)
        while self.model.minute < hhmm_to_min(args.start):
            self.model.step()
        self.rng = random.Random(args.seed)
        self.sim_date = datetime.strptime(args.date, "%Y-%m-%d")
        self.client = None
        self.sent = 0

    # ---------- MQTT ----------

    def connect(self):
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="dt-simulator")
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        for attempt in range(30):
            try:
                self.client.connect(self.args.host, self.args.port, keepalive=30)
                break
            except OSError:
                print(f"Broker not reachable at {self.args.host}:{self.args.port}, retrying ({attempt + 1}/30)")
                time.sleep(2)
        else:
            sys.exit("Could not connect to the MQTT broker")
        self.client.loop_start()

    def on_connect(self, client, userdata, flags, reason_code, properties):
        print(f"Connected to broker ({reason_code})")
        client.subscribe("campus/cmd/+", qos=1)
        client.subscribe("campus/sim/scenario", qos=1)

    def on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload)
            if msg.topic.startswith("campus/cmd/"):
                ac_id = msg.topic.split("/")[-1]
                self.model.apply_command(ac_id, payload)
                print(f"[CMD] {ac_id} <- {payload}")
            elif msg.topic == "campus/sim/scenario":
                self.model.apply_scenario(payload["name"], payload["target"],
                                          payload.get("active", True), payload.get("value"))
                print(f"[SCENARIO] {payload}")
        except (ValueError, KeyError) as exc:
            print(f"Ignored bad message on {msg.topic}: {exc}")

    def publish(self, topic, payload, qos=0):
        text = json.dumps(payload)
        if self.args.dry_run:
            print(topic, text)
            return
        self.client.publish(topic, text, qos=qos)
        self.sent += 1

    # ---------- data quality faults (so the pipeline has something to clean) ----------

    def corrupt(self, value):
        """Occasionally return a bad reading: spike or missing value."""
        if self.args.clean:
            return value
        r = self.rng.random()
        if r < 0.01:
            return round(value * self.rng.choice([3, -1]), 2)   # spike / impossible value
        if r < 0.015:
            return None                                       # dropped value
        return value

    # ---------- message building ----------

    def timestamp(self):
        t = self.sim_date + timedelta(days=self.model.day, minutes=self.model.minute)
        return t.strftime("%Y-%m-%dT%H:%M:%S") + "+04:00"

    def publish_tick(self):
        ts = self.timestamp()
        sensor_types = self.site["sensorTypes"]

        for room_id, room in self.model.rooms.items():
            values = {"temperature": round(room.temp + self.rng.gauss(0, 0.1), 2),
                      "humidity": round(room.humidity + self.rng.gauss(0, 0.5), 1),
                      "co2": round(room.co2 + self.rng.gauss(0, 10)),
                      "occupancy": room.occupancy}
            readings = []
            for st in sensor_types["room"]:
                if not self.args.clean and self.rng.random() < 0.005:
                    continue                                  # sensor missed this cycle
                readings.append({"sensorId": sensor_id(room_id, st["suffix"]), "type": st["type"],
                                 "value": self.corrupt(values[st["type"]]), "unit": st["unit"]})
            payload = {"roomId": room_id, "ts": ts, "readings": readings}
            self.publish(f"{BASE}/{room_id}/env", payload)
            if not self.args.clean and self.rng.random() < 0.01:
                self.publish(f"{BASE}/{room_id}/env", payload)   # duplicate delivery

        for ac_id, ac in self.model.acs.items():
            payload = {
                "acId": ac_id, "ts": ts,
                "mode": "on" if ac.on else "off",
                "setpoint": ac.setpoint,
                "fanSpeed": ac.fan_speed,
                "dampers": {k: round(v, 2) for k, v in ac.dampers.items()},
                "readings": [
                    {"sensorId": sensor_id(ac_id, "PWR"), "type": "power", "unit": "kW",
                     "value": self.corrupt(round(max(0.0, ac.power_kw), 2))},
                    {"sensorId": sensor_id(ac_id, "SAT"), "type": "supplyAirTemp", "unit": "C",
                     "value": self.corrupt(round(ac.supply_temp, 2))},
                ],
            }
            self.publish(f"{BASE}/hvac/{ac_id}/status", payload, qos=1)

        self.publish("campus/b1/outdoor/weather",
                     {"ts": ts, "temperature": round(self.model.outdoor_temp, 2),
                      "humidity": round(self.model.outdoor_humidity, 1)})

    # ---------- main loop ----------

    def run(self):
        if not self.args.dry_run:
            self.connect()
        print(f"Simulating {len(self.model.rooms)} rooms, {len(self.model.acs)} AC units, "
              f"1 sim minute every {self.args.interval}s, starting {self.args.start}")
        ticks = 0
        try:
            while self.args.ticks == 0 or ticks < self.args.ticks:
                self.model.step()
                self.publish_tick()
                ticks += 1
                if ticks % 10 == 0 and not self.args.dry_run:
                    r = self.model.rooms
                    summary = " ".join(f"{k}={v.temp:.1f}C/{v.co2:.0f}ppm/{v.occupancy}p" for k, v in r.items())
                    print(f"{self.timestamp()[11:16]} {summary}")
                time.sleep(self.args.interval)
        except KeyboardInterrupt:
            pass
        finally:
            if self.client:
                time.sleep(0.5)
                self.client.loop_stop()
                self.client.disconnect()
            print(f"Stopped after {ticks} ticks, {self.sent} messages sent")


def parse_args():
    p = argparse.ArgumentParser(description="Smart Classroom telemetry simulator")
    p.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    p.add_argument("--port", type=int, default=int(os.getenv("MQTT_PORT", "1883")))
    p.add_argument("--interval", type=float, default=float(os.getenv("SIM_INTERVAL", "2")),
                   help="real seconds per simulated minute")
    p.add_argument("--start", default=os.getenv("SIM_START", "07:30"), help="simulated start time HH:MM")
    p.add_argument("--date", default=os.getenv("SIM_DATE", "2026-11-23"))
    p.add_argument("--ticks", type=int, default=0, help="stop after N ticks (0 = run forever)")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--clean", action="store_true", help="disable injected data-quality faults")
    p.add_argument("--dry-run", action="store_true", help="print messages instead of publishing")
    return p.parse_args()


if __name__ == "__main__":
    Simulator(parse_args()).run()


