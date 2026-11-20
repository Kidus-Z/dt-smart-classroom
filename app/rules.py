"""Analytics layer 1: derived properties and rule-based alerts.

Called by the ingestor after every room or AC update. Keeps the latest state
of every room and AC in memory, computes new properties, and opens or
resolves alerts. Results are written back to the twin graph (so the twin
"knows" its condition) and to TimescaleDB (so we keep the history).
"""
from collections import deque
from datetime import datetime


def minutes_between(earlier, later):
    return (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds() / 60


def minute_of_day(ts):
    t = datetime.fromisoformat(ts)
    return t.hour * 60 + t.minute


def hhmm(text):
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def comfort_score(room, target_temp, th):
    """0-100. Starts at 100 and loses points for heat/cold, stale air and bad humidity."""
    score = 100.0
    temp, co2, hum = room.get("temperature"), room.get("co2"), room.get("humidity")
    if temp is not None:
        score -= max(0.0, abs(temp - target_temp) - 1.0) * 12        # 1 C of tolerance, then 12 points per C
    if co2 is not None:
        score -= max(0.0, co2 - 800) / 20                            # 800 ppm = fresh, 1000 ppm = -10
    if hum is not None:
        if hum < th["humidityMinPct"]:
            score -= (th["humidityMinPct"] - hum) * 2
        elif hum > th["humidityMaxPct"]:
            score -= (hum - th["humidityMaxPct"]) * 2
    return round(max(0.0, min(100.0, score)), 1)


def thermal_state(temp, target_temp, max_temp):
    if temp is None:
        return "UNKNOWN"
    if temp > max_temp:
        return "HOT"
    if temp > target_temp + 1.5:
        return "WARM"
    if temp < target_temp - 2:
        return "COOL"
    return "COMFORTABLE"


class Analyzer:
    FAULT_SUPPLY_TEMP_C = 17.0      # healthy supply air is about 13 C
    FAULT_MINUTES = 5               # must persist this long before we call it a fault

    def __init__(self, site, graph, history, forecaster=None):
        self.graph = graph
        self.history = history
        self.forecaster = forecaster
        self.sessions = site["classSessions"]
        self.temp_history = {r["roomId"]: deque(maxlen=6) for r in site["rooms"]}   # last 6 minutes
        self.outdoor_temp = None
        self.th = site["thresholds"]
        self.building_id = site["building"]["buildingId"]
        self.room_cfg = {r["roomId"]: r for r in site["rooms"]}
        self.ac_cfg = {a["acId"]: a for a in site["centralAcs"]}
        self.rooms = {rid: {} for rid in self.room_cfg}      # latest good values per room
        self.acs = {aid: {} for aid in self.ac_cfg}          # latest values per AC
        self.empty_since = {}           # roomId -> timestamp the room became empty
        self.fault_since = {}           # acId -> timestamp supply air went too warm
        self.open_alerts = {}           # alertId -> alert dict
        self.energy_kwh = 0.0
        self.wasted_kwh = 0.0
        # topology from the knowledge graph: which rooms each AC serves
        self.ac_rooms = graph.load_ac_rooms()
        self.room_ac = {room: ac for ac, rooms in self.ac_rooms.items() for room in rooms}

    # ---------- alerts ----------

    def is_open(self, alert_type, entity_id):
        return f"{alert_type}-{entity_id}" in self.open_alerts

    def set_alert(self, active, alert_type, entity_id, severity, message, ts):
        alert_id = f"{alert_type}-{entity_id}"
        if active and alert_id not in self.open_alerts:
            alert = {"alertId": alert_id, "type": alert_type, "entityId": entity_id,
                     "severity": severity, "message": message, "ts": ts}
            self.open_alerts[alert_id] = alert
            self.graph.open_alert(alert)
            self.history.log_alert(alert)
            print(f"[ALERT] {severity.upper()} {alert_id}: {message}")
        elif not active and alert_id in self.open_alerts:
            del self.open_alerts[alert_id]
            self.graph.resolve_alert(alert_id)
            self.history.resolve_alert(alert_id, ts)
            print(f"[RESOLVED] {alert_id}")

    # ---------- ML forecast ----------

    def upcoming_occupancy(self, room_id, ts, horizon=15):
        """Expected people in this room `horizon` minutes from now, from the timetable."""
        later = minute_of_day(ts) + horizon
        for s in self.sessions:
            if s["roomId"] == room_id and hhmm(s["startTime"]) <= later < hhmm(s["endTime"]):
                return s["expectedAttendance"]
        return 0

    def forecast_room(self, room_id, ts):
        if self.forecaster is None:
            return None
        room, hist = self.rooms[room_id], self.temp_history[room_id]
        ac = self.acs.get(self.room_ac.get(room_id), {})
        if not hist:
            return None
        return self.forecaster.predict({
            "temp_now": hist[-1],
            "temp_change_5min": hist[-1] - hist[0],
            "occupancy": room.get("occupancy"),
            "upcoming_occupancy": self.upcoming_occupancy(room_id, ts),
            "ac_power_kw": ac.get("powerKw"),
            "supply_air_c": ac.get("supplyAirTempC"),
            "outdoor_temp_c": self.outdoor_temp,
        })

    # ---------- rooms ----------

    def on_room(self, room_id, new_values, ts):
        room = self.rooms[room_id]
        room.update(new_values)
        if "temperature" in new_values:
            self.temp_history[room_id].append(new_values["temperature"])
        cfg, th = self.room_cfg[room_id], self.th
        temp, co2, hum, occ = room.get("temperature"), room.get("co2"), room.get("humidity"), room.get("occupancy")

        # derived properties
        score = comfort_score(room, cfg["targetTempC"], th)
        state = thermal_state(temp, cfg["targetTempC"], th["maxTempOccupiedC"])

        # rule 1: too hot while people are inside
        # hysteresis: open above the limit, close only once clearly back below it (stops flapping)
        hot_limit = th["maxTempOccupiedC"] - (0.5 if self.is_open("HIGH_TEMP", room_id) else 0)
        hot = temp is not None and bool(occ) and temp > hot_limit
        self.set_alert(hot, "HIGH_TEMP", room_id, "warning",
                       f"{cfg['name']} is {temp} C with {occ} people (limit {th['maxTempOccupiedC']} C)", ts)

        # rule 2: stale air
        co2_limit = th["maxCo2Ppm"] - (50 if self.is_open("HIGH_CO2", room_id) else 0)
        stale = co2 is not None and co2 > co2_limit
        self.set_alert(stale, "HIGH_CO2", room_id, "critical" if stale and co2 > 1500 else "warning",
                       f"{cfg['name']} CO2 is {co2} ppm (limit {th['maxCo2Ppm']} ppm). Increase ventilation.", ts)

        # rule 3: humidity outside the healthy band
        margin = 2 if self.is_open("HUMIDITY", room_id) else 0
        bad_hum = hum is not None and not th["humidityMinPct"] + margin <= hum <= th["humidityMaxPct"] - margin
        self.set_alert(bad_hum, "HUMIDITY", room_id, "info",
                       f"{cfg['name']} humidity is {hum}% (healthy {th['humidityMinPct']}-{th['humidityMaxPct']}%)", ts)

        # rule 4: cooling an empty room for too long
        ac_id = self.room_ac.get(room_id)
        ac_on = self.acs.get(ac_id, {}).get("mode") == "on"
        if occ == 0 and ac_on:
            self.empty_since.setdefault(room_id, ts)
            empty_min = minutes_between(self.empty_since[room_id], ts)
        else:
            self.empty_since.pop(room_id, None)
            empty_min = 0
        waste = empty_min >= th["emptyRoomWasteMinutes"]
        self.set_alert(waste, "ENERGY_WASTE", room_id, "info",
                       f"{cfg['name']} has been empty for {int(empty_min)} min while {ac_id} is cooling it", ts)

        # rule 6 (predictive): the ML model expects the room to pass the limit within 15 minutes
        predicted = self.forecast_room(room_id, ts)
        people_now_or_soon = bool(occ) or self.upcoming_occupancy(room_id, ts) > 0
        pred_limit = th["maxTempOccupiedC"] - (0.3 if self.is_open("PREDICTED_OVERHEAT", room_id) else 0)
        warn = (predicted is not None and predicted > pred_limit and people_now_or_soon
                and not self.is_open("HIGH_TEMP", room_id))
        self.set_alert(warn, "PREDICTED_OVERHEAT", room_id, "warning",
                       f"{cfg['name']} is forecast to reach {predicted} C within 15 min "
                       f"(now {temp} C). Pre-cool or check {ac_id}.", ts)

        alert_on = any(a["entityId"] == room_id for a in self.open_alerts.values())
        props = {"comfortScore": score, "thermalState": state, "alertStatus": alert_on}
        rows = [(ts, room_id, "comfortScore", score)]
        if predicted is not None:
            props["predictedTemp"] = predicted
            props["predictedStatus"] = "OVERHEAT_EXPECTED" if warn else "OK"
            rows.append((ts, room_id, "predictedTemp", predicted))
        self.graph.update_room(room_id, props)
        self.history.insert_derived(rows)

    # ---------- AC units ----------

    def on_ac(self, ac_id, new_values, ts):
        ac = self.acs[ac_id]
        ac.update(new_values)
        power, supply, on = ac.get("powerKw"), ac.get("supplyAirTempC"), ac.get("mode") == "on"
        served = self.ac_rooms.get(ac_id, [])

        # derived property: cooling efficiency = how much the air is cooled per kW of electricity
        room_temps = [self.rooms[r].get("temperature") for r in served if self.rooms[r].get("temperature") is not None]
        efficiency = None
        if on and power and supply is not None and room_temps:
            efficiency = round((sum(room_temps) / len(room_temps) - supply) / power, 3)

        # rule 5: AC fault = running but blowing warm air, for several minutes
        if on and supply is not None and supply > self.FAULT_SUPPLY_TEMP_C:
            self.fault_since.setdefault(ac_id, ts)
            fault = minutes_between(self.fault_since[ac_id], ts) >= self.FAULT_MINUTES
        else:
            self.fault_since.pop(ac_id, None)
            fault = False
        affected = ", ".join(served)
        self.set_alert(fault, "AC_FAULT", ac_id, "critical",
                       f"{ac_id} supply air is {supply} C (healthy about 13 C) while drawing {power} kW. "
                       f"Affected rooms: {affected}", ts)

        # energy bookkeeping: one AC message = one simulated minute
        if power:
            kwh = power / 60
            self.energy_kwh += kwh
            if on and served and all(self.rooms[r].get("occupancy") == 0 for r in served):
                self.wasted_kwh += kwh

        props = {"faultSuspected": fault, "alertStatus": fault}
        if efficiency is not None:
            props["coolingEfficiency"] = efficiency
        self.graph.update_ac(ac_id, props, {})
        self.graph.update_building({"totalEnergyKwh": round(self.energy_kwh, 2),
                                    "wastedEnergyKwh": round(self.wasted_kwh, 2)})
        rows = [(ts, self.building_id, "totalEnergyKwh", self.energy_kwh)]
        if efficiency is not None:
            rows.append((ts, ac_id, "coolingEfficiency", efficiency))
        self.history.insert_derived(rows)