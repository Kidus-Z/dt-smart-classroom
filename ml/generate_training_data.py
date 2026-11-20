"""STEP A: simulate many school days and save them as training data.

Same idea as the class notebook (simulate pump data, put it in a DataFrame,
save to CSV), but the data comes from our own physics model (simulator/model.py),
with random faults, crowds and open doors so the model sees problems too.

Run from the project root:
    python ml/generate_training_data.py
"""
import json
import random
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "simulator"))
from model import SiteModel, hhmm_to_min          # noqa: E402

SITE = json.loads((ROOT / "config" / "site.json").read_text())
DAYS = 40
HORIZON = 15            # predict the temperature this many minutes ahead
FEATURES = ["temp_now", "temp_change_5min", "occupancy", "upcoming_occupancy",
            "ac_power_kw", "supply_air_c", "outdoor_temp_c"]


def upcoming_occupancy(room_id, minute):
    """Expected number of people in HORIZON minutes, from the timetable."""
    later = minute + HORIZON
    for s in SITE["classSessions"]:
        if s["roomId"] == room_id and hhmm_to_min(s["startTime"]) <= later < hhmm_to_min(s["endTime"]):
            return s["expectedAttendance"]
    return 0


def simulate_day(day):
    rng = random.Random(day)
    model = SiteModel(SITE, start_minute=6 * 60, seed=day)
    room_of_vent = {v["roomId"]: v["acId"] for v in SITE["vents"]}

    # random events for this day, so the data includes problems
    events = []
    if rng.random() < 0.5:
        events.append((rng.randint(9 * 60, 15 * 60), "ac_fault", rng.choice(["AC-01", "AC-02"]), None))
    if rng.random() < 0.3:
        events.append((rng.randint(8 * 60, 16 * 60), "door_open", rng.choice(list(model.rooms)), None))
    if rng.random() < 0.3:
        events.append((rng.randint(8 * 60, 16 * 60), "crowd", rng.choice(["R-201", "R-202"]), rng.randint(35, 50)))

    rows, history = [], {r: [] for r in model.rooms}
    while model.minute < 20 * 60:
        for start, name, target, value in events:
            if model.minute == start:
                model.apply_scenario(name, target, True, value)
            if model.minute == start + 60 and name in ("door_open", "crowd"):
                model.apply_scenario(name, target, False)
        model.step()
        for room_id, room in model.rooms.items():
            ac = model.acs[room_of_vent[room_id]]
            measured = room.temp + rng.gauss(0, 0.1)          # what the sensor would read
            history[room_id].append(measured)
            past = history[room_id][-6] if len(history[room_id]) > 5 else measured
            rows.append({
                "day": day, "minute": model.minute, "room_id": room_id,
                "temp_now": round(measured, 2),
                "temp_change_5min": round(measured - past, 3),
                "occupancy": room.occupancy,
                "upcoming_occupancy": upcoming_occupancy(room_id, model.minute),
                "ac_power_kw": round(ac.power_kw, 2),
                "supply_air_c": round(ac.supply_temp, 2),
                "outdoor_temp_c": round(model.outdoor_temp, 2),
                "true_temp": room.temp,
            })

    df = pd.DataFrame(rows)
    # the target: this room's temperature HORIZON minutes later
    df["temp_in_15min"] = df.groupby("room_id")["temp_now"].shift(-HORIZON)
    return df.dropna(subset=["temp_in_15min"]).drop(columns=["true_temp"])


def main():
    df = pd.concat([simulate_day(d) for d in range(DAYS)], ignore_index=True)
    out = ROOT / "ml" / "training_data.csv"
    df.to_csv(out, index=False)
    print(f"Simulated {DAYS} days -> {len(df)} rows saved to {out}")
    print(df.head())


if __name__ == "__main__":
    main()
