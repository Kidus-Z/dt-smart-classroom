"""Writing to the two databases.

GraphStore   -> Memgraph:    the twin's current state (hot)
HistoryStore -> TimescaleDB: every reading over time (warm)
"""
import psycopg
from neo4j import GraphDatabase

class GraphStore:
    def __init__(self, uri):
        self.driver = GraphDatabase.driver(uri, auth=("", ""))

    def close(self):
        self.driver.close()

    def load_sensor_map(self):
        """Ask the graph which entity each sensor monitors: {sensorId: (label, entityId)}."""
        query = """
            MATCH (s:Sensor)-[:MONITORS]->(t)
            RETURN s.sensorId AS sensorId, labels(t)[0] AS label,
                   coalesce(t.roomId, t.acId) AS entityId
        """
        with self.driver.session() as session:
            return {r["sensorId"]: (r["label"], r["entityId"]) for r in session.run(query)}

    def update_sensors(self, readings, ts):
        """Mark sensors that sent a good value: lastValue, lastSeen, status."""
        with self.driver.session() as session:
            session.run("""
                UNWIND $readings AS r
                MATCH (s:Sensor {sensorId: r.sensorId})
                SET s.lastValue = r.value, s.lastSeen = $ts, s.status = 'OK'
            """, readings=readings, ts=ts).consume()

    def update_room(self, room_id, props):
        with self.driver.session() as session:
            session.run("MATCH (r:Room {roomId: $id}) SET r += $props",
                        id=room_id, props=props).consume()

    def update_ac(self, ac_id, props, dampers):
        with self.driver.session() as session:
            session.run("MATCH (ac:CentralAC {acId: $id}) SET ac += $props",
                        id=ac_id, props=props).consume()
            session.run("""
                UNWIND $dampers AS d
                MATCH (v:Vent {ventId: d.ventId})
                SET v.damperPosition = d.position
            """, dampers=[{"ventId": k, "position": v} for k, v in dampers.items()]).consume()

    def update_building(self, props):
        with self.driver.session() as session:
            session.run("MATCH (b:Building) SET b += $props", props=props).consume()

    def load_ac_rooms(self):
        """Ask the graph which rooms each AC serves: {acId: [roomId, ...]}."""
        query = """
            MATCH (ac:CentralAC)-[:FEEDS]->(:Vent)-[:SUPPLIES]->(r:Room)
            RETURN ac.acId AS acId, collect(r.roomId) AS rooms
        """
        with self.driver.session() as session:
            return {r["acId"]: sorted(r["rooms"]) for r in session.run(query)}

    def open_alert(self, alert):
        """Create an Alert node and connect it to the Room or CentralAC it is about."""
        with self.driver.session() as session:
            session.run("""
                MATCH (t) WHERE t.roomId = $a.entityId OR t.acId = $a.entityId
                MERGE (al:Alert {alertId: $a.alertId})
                SET al.type = $a.type, al.severity = $a.severity, al.message = $a.message,
                    al.timestamp = $a.ts, al.acknowledged = false
                MERGE (al)-[:RAISED_ON]->(t)
            """, a=alert).consume()

    def resolve_alert(self, alert_id):
        """The problem is gone: remove the Alert node (its history stays in TimescaleDB)."""
        with self.driver.session() as session:
            session.run("MATCH (al:Alert {alertId: $id}) DETACH DELETE al", id=alert_id).consume()


class HistoryStore:
    def __init__(self, dsn):
        self.conn = psycopg.connect(dsn, autocommit=True)
        self.ensure_tables()

    def close(self):
        self.conn.close()

    def insert_readings(self, rows):
        """rows: list of (time, sensor_id, entity_id, metric, value, quality)."""
        if not rows:
            return
        with self.conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO sensor_readings (time, sensor_id, entity_id, metric, value, quality) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                rows,
            )

    def ensure_tables(self):
        """Create the analytics tables if they do not exist yet (safe to run every start)."""
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS derived_metrics (
                time TIMESTAMPTZ NOT NULL, entity_id TEXT NOT NULL,
                metric TEXT NOT NULL, value DOUBLE PRECISION)""")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS alert_log (
                time TIMESTAMPTZ NOT NULL, alert_id TEXT NOT NULL, entity_id TEXT NOT NULL,
                alert_type TEXT NOT NULL, severity TEXT NOT NULL, message TEXT,
                resolved_at TIMESTAMPTZ)""")
        try:
            self.conn.execute("SELECT create_hypertable('derived_metrics', 'time', if_not_exists => TRUE)")
        except psycopg.Error:
            pass

    def insert_derived(self, rows):
        """rows: list of (time, entity_id, metric, value)."""
        with self.conn.cursor() as cur:
            cur.executemany("INSERT INTO derived_metrics (time, entity_id, metric, value) "
                            "VALUES (%s, %s, %s, %s)", rows)

    def log_alert(self, a):
        self.conn.execute("INSERT INTO alert_log (time, alert_id, entity_id, alert_type, severity, message) "
                          "VALUES (%s, %s, %s, %s, %s, %s)",
                          (a["ts"], a["alertId"], a["entityId"], a["type"], a["severity"], a["message"]))

    def resolve_alert(self, alert_id, ts):
        self.conn.execute("UPDATE alert_log SET resolved_at = %s WHERE alert_id = %s AND resolved_at IS NULL",
                          (ts, alert_id))