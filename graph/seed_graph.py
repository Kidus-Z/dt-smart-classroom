"""Builds the Smart Classroom twin graph in Memgraph from config/site.json.

Ontology (one node per entity type):
  Building, Floor, Room, CentralAC, Vent, Sensor, ClassSession, Alert
Relationships:
  (Building)-[:HAS_FLOOR]->(Floor)
  (Floor)-[:HAS_ROOM]->(Room)
  (CentralAC)-[:INSTALLED_ON]->(Floor)
  (CentralAC)-[:FEEDS]->(Vent)
  (Vent)-[:SUPPLIES]->(Room)
  (Sensor)-[:MONITORS]->(Room or CentralAC)
  (ClassSession)-[:SCHEDULED_IN]->(Room)
  (Alert)-[:RAISED_ON]->(Room or CentralAC)   created later by the app server
"""

import argparse
import json
from pathlib import Path
from neo4j import GraphDatabase

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "site.json"

UNIQUE_KEYS = {
    "Building": "buildingId",
    "Floor": "floorId",
    "Room": "roomId",
    "CentralAC": "acId",
    "Vent": "ventId",
    "Sensor": "sensorId",
    "ClassSession": "sessionId",
    "Alert": "alertId",
}

def sensor_id(entity_id, suffix):
    # R-201 + TEMP -> S-R201-TEMP
    return f"S-{entity_id.replace('-', '')}-{suffix}"

def build_sensor_list(site):
    room_sensors = []
    for room in site["rooms"]:
        for st in site["sensorTypes"]["room"]:
            room_sensors.append({
                "sensorId": sensor_id(room["roomId"], st["suffix"]),
                "type": st["type"], "unit": st["unit"],
                "accuracy": st["accuracy"], "device": st["device"],
                "targetId": room["roomId"],
            })
    ac_sensors = []
    for ac in site["centralAcs"]:
        for st in site["sensorTypes"]["ac"]:
            ac_sensors.append({
                "sensorId": sensor_id(ac["acId"], st["suffix"]),
                "type": st["type"], "unit": st["unit"],
                "accuracy": st["accuracy"], "device": st["device"],
                "targetId": ac["acId"],
            })
    return room_sensors, ac_sensors

def create_constraints(session):
    for label, key in UNIQUE_KEYS.items():
        for query in (f"CREATE INDEX ON :{label}({key})",
                      f"CREATE CONSTRAINT ON (n:{label}) ASSERT n.{key} IS UNIQUE"):
            try:
                session.run(query).consume()
            except Exception as exc:
                if "already exists" not in str(exc).lower():
                    print(f"  note: {query} -> {exc}")

def seed_building_and_floor(session, site):
    session.run("""
        MERGE (b:Building {buildingId: $b.buildingId})
        SET b.name = $b.name, b.location = $b.location
        MERGE (f:Floor {floorId: $f.floorId})
        SET f.level = $f.level
        MERGE (b)-[:HAS_FLOOR]->(f)
    """, b=site["building"], f=site["floor"])

def seed_rooms(session, site):
    session.run("""
        MATCH (f:Floor {floorId: $floorId})
        UNWIND $rooms AS r
        MERGE (room:Room {roomId: r.roomId})
        SET room.name = r.name, room.type = r.type, room.capacity = r.capacity,
            room.areaM2 = r.areaM2, room.targetTempC = r.targetTempC,
            room.alertStatus = false, room.thermalState = 'UNKNOWN'
        MERGE (f)-[:HAS_ROOM]->(room)
    """, floorId=site["floor"]["floorId"], rooms=site["rooms"])

def seed_acs_and_vents(session, site):
    session.run("""
        MATCH (f:Floor {floorId: $floorId})
        UNWIND $acs AS a
        MERGE (ac:CentralAC {acId: a.acId})
        SET ac.model = a.model, ac.ratedPowerKw = a.ratedPowerKw,
            ac.supplyTempSetpointC = a.supplyTempSetpointC,
            ac.status = 'UNKNOWN', ac.alertStatus = false
        MERGE (ac)-[:INSTALLED_ON]->(f)
    """, floorId=site["floor"]["floorId"], acs=site["centralAcs"])

    session.run("""
        UNWIND $vents AS v
        MATCH (ac:CentralAC {acId: v.acId}), (room:Room {roomId: v.roomId})
        MERGE (vent:Vent {ventId: v.ventId})
        SET vent.maxAirflowCfm = v.maxAirflowCfm, vent.damperPosition = 0.0
        MERGE (ac)-[:FEEDS]->(vent)
        MERGE (vent)-[:SUPPLIES]->(room)
    """, vents=site["vents"])

def seed_sensors(session, site):
    room_sensors, ac_sensors = build_sensor_list(site)

    session.run("""
        UNWIND $sensors AS s
        MATCH (room:Room {roomId: s.targetId})
        MERGE (sensor:Sensor {sensorId: s.sensorId})
        SET sensor.type = s.type, sensor.unit = s.unit, sensor.accuracy = s.accuracy,
            sensor.device = s.device, sensor.status = 'UNKNOWN'
        MERGE (sensor)-[:MONITORS]->(room)
    """, sensors=room_sensors)

    session.run("""
        UNWIND $sensors AS s
        MATCH (ac:CentralAC {acId: s.targetId})
        MERGE (sensor:Sensor {sensorId: s.sensorId})
        SET sensor.type = s.type, sensor.unit = s.unit, sensor.accuracy = s.accuracy,
            sensor.device = s.device, sensor.status = 'UNKNOWN'
        MERGE (sensor)-[:MONITORS]->(ac)
    """, sensors=ac_sensors)

def seed_sessions(session, site):
    session.run("""
        UNWIND $sessions AS s
        MATCH (room:Room {roomId: s.roomId})
        MERGE (cs:ClassSession {sessionId: s.sessionId})
        SET cs.course = s.course, cs.startTime = s.startTime, cs.endTime = s.endTime,
            cs.expectedAttendance = s.expectedAttendance, cs.isActive = false
        MERGE (cs)-[:SCHEDULED_IN]->(room)
    """, sessions=site["classSessions"])

def print_summary(session):
    print("\nNodes by label:")
    for rec in session.run("MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY label"):
        print(f"  {rec['label']:<13} {rec['n']}")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--uri", default="bolt://localhost:7687")
    parser.add_argument("--reset", action="store_true", help="delete the whole graph first")
    args = parser.parse_args()

    site = json.loads(CONFIG_PATH.read_text())
    driver = GraphDatabase.driver(args.uri, auth=("", ""))

    with driver.session() as session:
        if args.reset:
            session.run("MATCH (n) DETACH DELETE n")
            print("Graph wiped")
        create_constraints(session)
        seed_building_and_floor(session, site)
        seed_rooms(session, site)
        seed_acs_and_vents(session, site)
        seed_sensors(session, site)
        seed_sessions(session, site)
        print_summary(session)

    driver.close()
if __name__ == "__main__":
    main()