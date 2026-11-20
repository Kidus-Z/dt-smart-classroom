"""MQTT ingestion: receive -> clean -> contextualize -> store.

Subscribes to everything the building publishes (campus/b1/#), cleans each
reading, uses the knowledge graph to find what each sensor monitors, then
updates the twin in Memgraph and appends the history to TimescaleDB.
"""
import json

import paho.mqtt.client as mqtt

from cleaning import Cleaner
from rules import Analyzer

# sensor type -> property name on the Room / CentralAC node
ROOM_PROPS = {"temperature": "temperature", "humidity": "humidity", "co2": "co2", "occupancy": "occupancy"}
AC_PROPS = {"power": "powerKw", "supplyAirTemp": "supplyAirTempC"}


class Ingestor:
    def __init__(self, graph, history, mqtt_host, mqtt_port, site, forecaster=None):
        self.graph = graph
        self.history = history
        self.host = mqtt_host
        self.port = mqtt_port
        self.building_id = site["building"]["buildingId"]
        self.cleaner = Cleaner()
        self.sensor_map = graph.load_sensor_map()     # contextualization comes from the graph
        self.analyzer = Analyzer(site, graph, history, forecaster)
        self.last_message_ts = None
        self.errors = 0
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="dt-app-server")
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message

    # ---------- connection ----------

    def start(self):
        self.client.connect(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def stop(self):
        self.client.loop_stop()
        self.client.disconnect()

    def publish(self, topic, payload):
        """Send a command from the twin back to the physical side (two-way link)."""
        info = self.client.publish(topic, json.dumps(payload), qos=1)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def on_connect(self, client, userdata, flags, reason_code, properties):
        print(f"App server connected to broker ({reason_code}), {len(self.sensor_map)} sensors known")
        client.subscribe("campus/b1/#", qos=1)

    # ---------- every message ----------

    def on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
            if self.cleaner.is_duplicate(msg.topic, data.get("ts")):
                return
            self.last_message_ts = data.get("ts")
            if msg.topic.endswith("/env"):
                self.handle_room(data)
            elif "/hvac/" in msg.topic:
                self.handle_ac(data)
            elif msg.topic.endswith("/weather"):
                self.handle_weather(data)
        except Exception as exc:              # one bad message must never stop ingestion
            self.errors += 1
            print(f"Error handling {msg.topic}: {exc}")

    def clean_readings(self, readings, ts):
        """Check every reading. Returns (good readings for the graph, rows for the history table)."""
        good, rows = [], []
        for r in readings:
            sid = r.get("sensorId")
            if sid not in self.sensor_map:
                self.cleaner.stats["unknown"] += 1
                continue
            label, entity_id = self.sensor_map[sid]
            quality, value = self.cleaner.check(sid, r["type"], r.get("value"))
            rows.append((ts, sid, entity_id, r["type"], value, quality))
            if quality == "good":
                good.append({"sensorId": sid, "type": r["type"], "value": value})
        return good, rows

    # ---------- one handler per kind of message ----------

    def handle_room(self, data):
        ts = data["ts"]
        good, rows = self.clean_readings(data.get("readings", []), ts)
        self.history.insert_readings(rows)
        if good:
            self.graph.update_sensors(good, ts)
            props = {ROOM_PROPS[g["type"]]: g["value"] for g in good}
            props["lastUpdated"] = ts
            self.graph.update_room(data["roomId"], props)
            self.analyzer.on_room(data["roomId"], props, ts)

    def handle_ac(self, data):
        ts = data["ts"]
        good, rows = self.clean_readings(data.get("readings", []), ts)
        self.history.insert_readings(rows)
        if good:
            self.graph.update_sensors(good, ts)
        props = {AC_PROPS[g["type"]]: g["value"] for g in good}
        props.update({
            "mode": data.get("mode"),
            "setpoint": data.get("setpoint"),
            "fanSpeed": data.get("fanSpeed"),
            "status": "RUNNING" if data.get("mode") == "on" else "OFF",
            "lastUpdated": ts,
        })
        self.graph.update_ac(data["acId"], props, data.get("dampers", {}))
        self.analyzer.on_ac(data["acId"], props, ts)

    def handle_weather(self, data):
        ts = data["ts"]
        self.analyzer.outdoor_temp = data.get("temperature")
        rows = [(ts, "EXT-WEATHER", self.building_id, "outdoorTemp", data.get("temperature"), "good"),
                (ts, "EXT-WEATHER", self.building_id, "outdoorHumidity", data.get("humidity"), "good")]
        self.history.insert_readings(rows)
        self.graph.update_building({"outdoorTempC": data.get("temperature"),
                                    "outdoorHumidity": data.get("humidity"), "lastUpdated": ts})