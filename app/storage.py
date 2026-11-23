"""Writing to the two databases.

GraphStore   -> Memgraph:    the twin's current state (hot)
HistoryStore -> TimescaleDB: every reading over time (warm)
"""
import json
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

    # reads for the API
    def get_rooms(self):
        """Every room's properties plus the AC that serves it."""
        query = """
            MATCH (r:Room)
            OPTIONAL MATCH (ac:CentralAC)-[:FEEDS]->(:Vent)-[:SUPPLIES]->(r)
            RETURN properties(r) AS room, ac.acId AS acId
        """
        with self.driver.session() as session:
            rooms = [{**rec["room"], "servedBy": rec["acId"]} for rec in session.run(query)]
        return sorted(rooms, key=lambda r: r["roomId"])

    def get_acs(self):
        """Every AC's properties plus its vents and the rooms they supply."""
        query = """
            MATCH (ac:CentralAC)
            OPTIONAL MATCH (ac)-[:FEEDS]->(v:Vent)-[:SUPPLIES]->(r:Room)
            RETURN properties(ac) AS ac, v.ventId AS ventId, v.damperPosition AS damper, r.roomId AS roomId
        """
        acs = {}
        with self.driver.session() as session:
            for rec in session.run(query):
                ac = acs.setdefault(rec["ac"]["acId"], {**rec["ac"], "vents": []})
                if rec["ventId"]:
                    ac["vents"].append({"ventId": rec["ventId"], "damperPosition": rec["damper"], "roomId": rec["roomId"]})
        return [acs[k] for k in sorted(acs)]

    def get_building(self):
        with self.driver.session() as session:
            rec = session.run("MATCH (b:Building) RETURN properties(b) AS b").single()
        return rec["b"] if rec else {}

    def get_graph(self):
        """The whole knowledge graph as nodes and edges, for drawing it in a dashboard."""
        id_keys = ["buildingId", "floorId", "roomId", "acId", "ventId", "sensorId", "sessionId", "alertId"]
        with self.driver.session() as session:
            node_rows = list(session.run("MATCH (n) RETURN id(n) AS id, labels(n)[0] AS label, properties(n) AS props"))
            edge_rows = list(session.run("MATCH (a)-[r]->(b) RETURN id(a) AS source, id(b) AS target, type(r) AS type"))
        key_of = {}
        nodes = []
        for row in node_rows:
            props = row["props"]
            key = next((props[k] for k in id_keys if k in props), str(row["id"]))
            key_of[row["id"]] = key
            nodes.append({"id": key, "label": row["label"], "name": props.get("name", key), "properties": props})
        edges = [{"source": key_of[e["source"]], "target": key_of[e["target"]], "type": e["type"]} for e in edge_rows]
        return {"nodes": nodes, "edges": edges}


class HistoryStore:
    DERIVED = {"comfortScore", "predictedTemp", "coolingEfficiency", "totalEnergyKwh"}

    def __init__(self, dsn):
        self.dsn = dsn
        self.conn = psycopg.connect(dsn, autocommit=True)       # used by the ingestion thread
        self.ensure_tables()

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
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS command_log (
                time TIMESTAMPTZ NOT NULL DEFAULT now(), target_id TEXT NOT NULL,
                command JSONB NOT NULL, source TEXT NOT NULL DEFAULT 'api')""")
        try:
            self.conn.execute("SELECT create_hypertable('derived_metrics', 'time', if_not_exists => TRUE)")
        except psycopg.Error:
            pass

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

    # reads for the API (each opens its own short connection)
    def get_history(self, entity_id, metric, minutes, until=None):
        """The last `minutes` of one metric for one room/AC, ending at `until`
        (the twin's current simulated time); if not given, at the newest reading."""
        table = "derived_metrics" if metric in self.DERIVED else "sensor_readings"
        quality = "" if table == "derived_metrics" else "AND quality = 'good'"
        end = "%(until)s::timestamptz" if until else \
              f"(SELECT max(time) FROM {table} WHERE entity_id = %(e)s AND metric = %(m)s)"
        query = f"""
            SELECT time, value FROM {table}
            WHERE entity_id = %(e)s AND metric = %(m)s {quality}
              AND time >  {end} - make_interval(mins => %(min)s)
              AND time <= {end}
            ORDER BY time"""
        with psycopg.connect(self.dsn) as conn:
            rows = conn.execute(query, {"e": entity_id, "m": metric, "min": minutes, "until": until}).fetchall()
        return [{"time": t.isoformat(), "value": v} for t, v in rows]

    def get_alert_history(self, limit):
        query = """SELECT time, resolved_at, alert_id, entity_id, alert_type, severity, message
                   FROM alert_log ORDER BY time DESC LIMIT %s"""
        with psycopg.connect(self.dsn) as conn:
            rows = conn.execute(query, (limit,)).fetchall()
        return [{"openedAt": r[0].isoformat(), "resolvedAt": r[1].isoformat() if r[1] else None,
                 "alertId": r[2], "entityId": r[3], "type": r[4], "severity": r[5], "message": r[6]}
                for r in rows]

    def log_command(self, target_id, command):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("INSERT INTO command_log (target_id, command) VALUES (%s, %s)",
                         (target_id, json.dumps(command)))