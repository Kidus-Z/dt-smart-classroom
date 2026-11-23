"""The REST + WebSocket API: how dashboards read the twin and send commands.

READ   GET  /api/rooms, /api/acs, /api/building, /api/graph, /api/alerts, /api/history,
            /api/analytics/model
WRITE  POST /api/commands/{acId}   twin -> MQTT -> physical AC (two-way link)
DEMO   POST /api/scenarios         inject faults for the demo (simulator only)
LIVE   WS   /ws/live               pushes a full snapshot every 2 seconds
"""
import asyncio
import json
from pathlib import Path
from typing import Literal
from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

router = APIRouter()
state = {}


# request bodies (validated automatically by FastAPI)

class Command(BaseModel):
    mode: Literal["on", "off"] | None = None
    setpoint: float | None = Field(default=None, ge=16, le=30)
    fanSpeed: Literal["low", "med", "high"] | None = None


class Scenario(BaseModel):
    name: Literal["ac_fault", "door_open", "crowd"]
    target: str
    active: bool = True
    value: int | None = None


# read the twin
@router.get("/api/rooms")
def rooms():
    return state["graph"].get_rooms()

@router.get("/api/acs")
def acs():
    return state["graph"].get_acs()

@router.get("/api/building")
def building():
    analyzer = state["ingestor"].analyzer
    return {**state["graph"].get_building(),
            "openAlerts": len(analyzer.open_alerts),
            "lastMessageTs": state["ingestor"].last_message_ts}

@router.get("/api/graph")
def graph():
    return state["graph"].get_graph()


@router.get("/api/analytics/model")
def model_metrics():
    """Offline test results of the three forecast models (written by ml/train_model.py)."""
    path = Path(__file__).resolve().parent.parent / "ml" / "metrics.json"
    if not path.exists():
        raise HTTPException(404, "ml/metrics.json not found. Run ml/train_model.py first.")
    return json.loads(path.read_text())


@router.get("/api/alerts")
def alerts(history: int = Query(default=0, ge=0, le=500)):
    """Open alerts; add ?history=50 to also get the last 50 from the log."""
    result = {"open": list(state["ingestor"].analyzer.open_alerts.values())}
    if history:
        result["history"] = state["history"].get_alert_history(history)
    return result

@router.get("/api/history")
def history(entity: str, metric: str, minutes: int = Query(default=60, ge=1, le=24 * 60)):
    """e.g. /api/history?entity=R-201&metric=temperature&minutes=60"""
    now = state["ingestor"].last_message_ts          # the twin's current simulated time
    return {"entity": entity, "metric": metric, "minutes": minutes, "until": now,
            "points": state["history"].get_history(entity, metric, minutes, until=now)}


#  act on the physical system
@router.post("/api/commands/{ac_id}")
def send_command(ac_id: str, cmd: Command):
    known = {a["acId"] for a in state["site"]["centralAcs"]}
    if ac_id not in known:
        raise HTTPException(status_code=404, detail=f"Unknown AC {ac_id}. Known: {sorted(known)}")
    payload = cmd.model_dump(exclude_none=True)
    if not payload:
        raise HTTPException(status_code=400, detail="Send at least one of: mode, setpoint, fanSpeed")
    topic = f"campus/cmd/{ac_id}"
    if not state["ingestor"].publish(topic, payload):
        raise HTTPException(status_code=503, detail="MQTT broker not reachable")
    state["history"].log_command(ac_id, payload)
    return {"sent": True, "topic": topic, "command": payload}


@router.post("/api/scenarios")
def send_scenario(scenario: Scenario):
    payload = scenario.model_dump(exclude_none=True)
    if not state["ingestor"].publish("campus/sim/scenario", payload):
        raise HTTPException(status_code=503, detail="MQTT broker not reachable")
    return {"sent": True, "scenario": payload}

# live updates
def snapshot():
    analyzer = state["ingestor"].analyzer
    return {
        "lastMessageTs": state["ingestor"].last_message_ts,
        "rooms": state["graph"].get_rooms(),
        "acs": state["graph"].get_acs(),
        "building": state["graph"].get_building(),
        "alerts": list(analyzer.open_alerts.values()),
    }
@router.websocket("/ws/live")
async def live(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.send_json(await asyncio.to_thread(snapshot))
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        pass