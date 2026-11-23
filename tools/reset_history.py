"""Delete all recorded history (readings, derived values, alerts, commands) for a clean run.

Every simulator run uses the same simulated date, so old runs mix with new ones in
charts and exports. Run this before recording the demo or exporting a fresh dataset.
The knowledge graph in Memgraph is NOT touched.

Run from the project root (Docker running, app server stopped):
    python tools/reset_history.py
"""
import os

import psycopg

DSN = os.getenv("TIMESCALE_DSN", "postgresql://twin:twin@localhost:5432/telemetry")
TABLES = ["sensor_readings", "derived_metrics", "alert_log", "command_log"]

answer = input(f"Delete ALL rows from {', '.join(TABLES)}? Type yes: ")
if answer.strip().lower() != "yes":
    print("Cancelled.")
else:
    with psycopg.connect(DSN, autocommit=True) as conn:
        for table in TABLES:
            exists = conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]
            if exists:
                conn.execute(f"TRUNCATE {table}")
                print(f"  emptied {table}")
    print("Done. Restart the app server and the simulator for a clean run.")