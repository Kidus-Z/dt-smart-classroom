"""Data cleaning for incoming sensor readings.

Every reading gets a quality label:
  good      passed all checks, used to update the twin
  missing   the sensor sent no value (null)
  rejected  physically impossible, or jumped too fast to be real
"""

# lowest and highest value a sensor of this type can physically report
VALID_RANGE = {
    "temperature":   (-10, 60),
    "humidity":      (0, 100),
    "co2":           (300, 5000),
    "occupancy":     (0, 200),
    "power":         (0, 50),
    "supplyAirTemp": (0, 50),
}

# biggest believable change between two readings one simulated minute apart
MAX_STEP = {
    "temperature":   3,
    "humidity":      10,
    "co2":           400,
    "occupancy":     15,
    "power":         14,
    "supplyAirTemp": 16,
}


class Cleaner:
    def __init__(self):
        self.last_good = {}      # sensorId -> last accepted value
        self.pending = {}        # sensorId -> a big jump we have not confirmed yet
        self.last_ts = {}        # topic -> timestamp of the last message
        self.stats = {"messages": 0, "duplicates": 0, "good": 0, "missing": 0, "rejected": 0, "unknown": 0}

    def is_duplicate(self, topic, ts):
        """Same topic with the same timestamp as the previous message = duplicate delivery."""
        self.stats["messages"] += 1
        if self.last_ts.get(topic) == ts:
            self.stats["duplicates"] += 1
            return True
        self.last_ts[topic] = ts
        return False

    def check(self, sensor_id, sensor_type, value):
        """Return (quality, value) for one reading."""
        if value is None:
            self.stats["missing"] += 1
            return "missing", None

        low, high = VALID_RANGE.get(sensor_type, (float("-inf"), float("inf")))
        if not low <= value <= high:
            self.stats["rejected"] += 1
            return "rejected", value

        last = self.last_good.get(sensor_id)
        step = MAX_STEP.get(sensor_type)
        if last is not None and step is not None and abs(value - last) > step:
            # a big jump: accept it only if the next reading confirms it
            confirm = self.pending.get(sensor_id)
            if confirm is None or abs(value - confirm) > step:
                self.pending[sensor_id] = value
                self.stats["rejected"] += 1
                return "rejected", value

        self.pending.pop(sensor_id, None)
        self.last_good[sensor_id] = value
        self.stats["good"] += 1
        return "good", value