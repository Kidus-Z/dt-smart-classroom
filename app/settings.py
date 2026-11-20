"""All connection settings in one place.

Each value can be overridden with an environment variable, so the same code
runs on Windows (localhost) and later inside Docker (service names).
"""
import os
from pathlib import Path

MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MEMGRAPH_URI = os.getenv("MEMGRAPH_URI", "bolt://localhost:7687")
TIMESCALE_DSN = os.getenv("TIMESCALE_DSN", "postgresql://twin:twin@localhost:5432/telemetry")
SITE_CONFIG = Path(os.getenv("SITE_CONFIG", Path(__file__).resolve().parent.parent / "config" / "site.json"))
MODEL_PATH = Path(os.getenv("MODEL_PATH", Path(__file__).resolve().parent.parent / "ml" / "temp_forecast.joblib"))