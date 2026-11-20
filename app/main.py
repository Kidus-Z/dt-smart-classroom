"""Smart Classroom Digital Twin: application server.

Run from the project root:
    uvicorn main:app --app-dir app --port 8000
"""
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI

import settings
from forecast import Forecaster
from ingestion import Ingestor
from storage import GraphStore, HistoryStore

state = {}


@asynccontextmanager
async def lifespan(app):
    site = json.loads(settings.SITE_CONFIG.read_text())
    graph = GraphStore(settings.MEMGRAPH_URI)
    history = HistoryStore(settings.TIMESCALE_DSN)
    forecaster = Forecaster(settings.MODEL_PATH)
    ingestor = Ingestor(graph, history, settings.MQTT_HOST, settings.MQTT_PORT, site, forecaster)
    ingestor.start()
    state.update(site=site, graph=graph, history=history, ingestor=ingestor)
    yield
    ingestor.stop()
    graph.close()
    history.close()


app = FastAPI(title="Smart Classroom Digital Twin", lifespan=lifespan)


@app.get("/health")
def health():
    ingestor = state["ingestor"]
    return {
        "status": "ok",
        "sensorsKnown": len(ingestor.sensor_map),
        "lastMessageTs": ingestor.last_message_ts,
        "dataQuality": ingestor.cleaner.stats,
        "errors": ingestor.errors,
        "openAlerts": list(ingestor.analyzer.open_alerts.values()),
        "energyKwh": round(ingestor.analyzer.energy_kwh, 2),
        "wastedEnergyKwh": round(ingestor.analyzer.wasted_kwh, 2),
    }