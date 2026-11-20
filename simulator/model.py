"""Physical model of one floor: rooms, central AC units and vents.

Each call to step() advances the simulation by one simulated minute.
The model is kept separate from MQTT so it can also be used offline
(for example to generate training data for the ML model).
"""
import math
import random
from dataclasses import dataclass, field

def sensor_id(entity_id, suffix):
    """S-R201-TEMP, S-AC01-PWR ... must match the ids created by graph/seed_graph.py"""
    return f"S-{entity_id.replace('-', '')}-{suffix}"

def hhmm_to_min(text):
    h, m = text.split(":")
    return int(h) * 60 + int(m)

OUTDOOR_CO2 = 420.0

@dataclass
class RoomState:
    cfg: dict
    temp: float = 27.0
    humidity: float = 50.0
    co2: float = OUTDOOR_CO2
    occupancy: int = 0
    door_open: bool = False
    crowd_override: int | None = None

@dataclass
class AcState:
    cfg: dict
    on: bool = False
    manual_override: bool = False      # set when the twin/dashboard sends a command
    setpoint: float = 22.0
    fan_speed: str = "med"             # low / med / high
    health: float = 1.0                # 1.0 = healthy, lower = degraded coil/compressor
    fault_active: bool = False
    power_kw: float = 0.0
    supply_temp: float = 13.0
    dampers: dict = field(default_factory=dict)

FAN_ACH = {"low": 2.5, "med": 3.3, "high": 6.0}   # fresh-air changes per hour

class SiteModel:
    def __init__(self, site, start_minute=7 * 60, seed=None):
        self.site = site
        self.rng = random.Random(seed)
        self.minute = start_minute                 # minutes since midnight (sim clock)
        self.day = 0
        self.rooms = {r["roomId"]: RoomState(cfg=r) for r in site["rooms"]}
        self.acs = {a["acId"]: AcState(cfg=a, setpoint=site["bmsSchedule"]["defaultSetpointC"])
                    for a in site["centralAcs"]}
        self.vents = {v["ventId"]: v for v in site["vents"]}
        self.sessions = site["classSessions"]
        self.outdoor_temp = 27.0
        self.outdoor_humidity = 55.0

    # ---------- inputs (scenarios and commands) ----------
    def apply_command(self, ac_id, cmd):
        ac = self.acs[ac_id]
        if "mode" in cmd:
            ac.on = cmd["mode"] == "on"
            ac.manual_override = True
        if "setpoint" in cmd:
            ac.setpoint = float(cmd["setpoint"])
        if "fanSpeed" in cmd and cmd["fanSpeed"] in FAN_ACH:
            ac.fan_speed = cmd["fanSpeed"]
        if cmd.get("releaseOverride"):
            ac.manual_override = False

    def apply_scenario(self, name, target, active=True, value=None):
        if name == "ac_fault":
            ac = self.acs[target]
            ac.fault_active = active
            if not active:
                ac.health = 1.0        # technician repaired the unit
        elif name == "door_open":
            self.rooms[target].door_open = active
        elif name == "crowd":
            self.rooms[target].crowd_override = int(value) if active else None
        else:
            raise ValueError(f"unknown scenario {name}")

    # ---------- helpers ----------
    def expected_attendance(self, room_id):
        for s in self.sessions:
            if s["roomId"] != room_id:
                continue
            start, end = hhmm_to_min(s["startTime"]), hhmm_to_min(s["endTime"])
            if start <= self.minute < end:
                # people trickle in over 5 minutes and leave over the last 5
                ramp = min(1.0, (self.minute - start + 1) / 5, (end - self.minute) / 5)
                return s["expectedAttendance"] * ramp
        return 0

    def _bms_on(self):
        sched = self.site["bmsSchedule"]
        return hhmm_to_min(sched["acOnTime"]) <= self.minute < hhmm_to_min(sched["acOffTime"])

    # ---------- one simulated minute ----------
    def step(self):
        rng = self.rng
        hour = self.minute / 60
        # Dubai November: about 24 C at dawn, 31 C mid-afternoon
        self.outdoor_temp = 27.5 + 3.5 * math.sin(2 * math.pi * (hour - 9) / 24) + rng.gauss(0, 0.1)
        self.outdoor_humidity = 55 - 10 * math.sin(2 * math.pi * (hour - 9) / 24)

        # occupancy
        for room in self.rooms.values():
            target = room.crowd_override if room.crowd_override is not None \
                else self.expected_attendance(room.cfg["roomId"])
            if target > 0:
                room.occupancy = max(0, round(target + rng.gauss(0, 1)))
            else:
                room.occupancy = 0

        # AC units: BMS schedule unless the twin has overridden them
        for ac in self.acs.values():
            if not ac.manual_override:
                ac.on = self._bms_on()
            if ac.fault_active:
                ac.health = max(0.35, ac.health - 0.015)   # degrades over about 40 minutes

            my_vents = [v for v in self.vents.values() if v["acId"] == ac.cfg["acId"]]
            for v in my_vents:
                room = self.rooms[v["roomId"]]
                if ac.on:
                    # proportional damper control towards the setpoint
                    ac.dampers[v["ventId"]] = min(1.0, max(0.1, 0.3 + 0.5 * (room.temp - ac.setpoint)))
                else:
                    ac.dampers[v["ventId"]] = 0.0

            if ac.on:
                avg_damper = sum(ac.dampers.values()) / max(1, len(ac.dampers))
                fan_factor = {"low": 0.9, "med": 1.0, "high": 1.12}[ac.fan_speed]
                # a degraded unit works harder (more power) for less cooling
                ac.power_kw = ac.cfg["ratedPowerKw"] * (0.25 + 0.75 * avg_damper) * fan_factor \
                    * (1 + 0.6 * (1 - ac.health)) + rng.gauss(0, 0.08)
                ac.supply_temp = ac.cfg["supplyTempSetpointC"] + (1 - ac.health) * 14 + rng.gauss(0, 0.15)
            else:
                ac.power_kw = 0.0
                ac.supply_temp += 0.1 * (self.outdoor_temp - 3 - ac.supply_temp)

        # room physics
        for v in self.vents.values():
            ac = self.acs[v["acId"]]
            room = self.rooms[v["roomId"]]
            area = room.cfg["areaM2"]
            volume = area * 3.0

            leak = 0.012 * (4 if room.door_open else 1)
            heat_people = room.occupancy * 0.1           # about 100 W per person (kW)
            heat_equipment = room.cfg["equipmentLoadKw"] if 7 * 60 <= self.minute < 18 * 60 else 0.1
            heat_gain = (heat_people + heat_equipment) * 2.2 / area   # deg C per minute

            damper = ac.dampers.get(v["ventId"], 0.0)
            cooling = 0.0
            if ac.on:
                airflow_factor = v["maxAirflowCfm"] / 1000 / (area / 60)
                fan_boost = {"low": 0.85, "med": 1.0, "high": 1.15}[ac.fan_speed]
                cooling = 0.2 * damper * airflow_factor * fan_boost * max(0.0, room.temp - ac.supply_temp) / 10

            room.temp += leak * (self.outdoor_temp - room.temp) + heat_gain - cooling + rng.gauss(0, 0.02)

            # CO2: people generate it, ventilation removes it
            ach = (FAN_ACH[ac.fan_speed] * damper / 0.6 if ac.on else 0.5) + (3 if room.door_open else 0)
            ach = max(0.5, ach)
            co2_gen = room.occupancy * 0.3 / (volume * 1000) * 1e6   # ppm per minute
            room.co2 += co2_gen - (ach / 60) * (room.co2 - OUTDOOR_CO2) + rng.gauss(0, 3)
            room.co2 = max(OUTDOOR_CO2 - 20, room.co2)

            # humidity: drifts to outdoor, people add moisture, AC removes it
            room.humidity += 0.01 * (self.outdoor_humidity - room.humidity) \
                + 0.004 * room.occupancy * 60 / area - (0.15 * damper if ac.on else 0) + rng.gauss(0, 0.05)
            room.humidity = min(95, max(15, room.humidity))

        self.minute += 1
        if self.minute >= 24 * 60:
            self.minute = 0
            self.day += 1

