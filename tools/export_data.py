"""Export the twin's history from TimescaleDB to CSV files (for Tableau or Excel).

Run from the project root while Docker is running:
    python tools/export_data.py
Files are written to the exports/ folder.
"""
import csv
import os
from pathlib import Path
import psycopg

DSN = os.getenv("TIMESCALE_DSN", "postgresql://twin:twin@localhost:5432/telemetry")
OUT = Path(__file__).resolve().parent.parent / "exports"

QUERIES = {
    # one row per room per minute: the easiest table to chart in Tableau
    "room_timeseries.csv": """
        SELECT r.time, r.entity_id AS room_id,
               max(r.value) FILTER (WHERE r.metric = 'temperature') AS temperature_c,
               max(r.value) FILTER (WHERE r.metric = 'humidity')    AS humidity_pct,
               max(r.value) FILTER (WHERE r.metric = 'co2')         AS co2_ppm,
               max(r.value) FILTER (WHERE r.metric = 'occupancy')   AS occupancy,
               max(d.value) FILTER (WHERE d.metric = 'comfortScore')  AS comfort_score,
               max(d.value) FILTER (WHERE d.metric = 'predictedTemp') AS predicted_temp_in_15min_c
        FROM sensor_readings r
        LEFT JOIN derived_metrics d
               ON d.time = r.time AND d.entity_id = r.entity_id
        WHERE r.entity_id LIKE 'R-%' AND r.quality = 'good'
        GROUP BY r.time, r.entity_id
        ORDER BY r.time, r.entity_id""",
    # one row per AC per minute
    "ac_timeseries.csv": """
        SELECT r.time, r.entity_id AS ac_id,
               max(r.value) FILTER (WHERE r.metric = 'power')         AS power_kw,
               max(r.value) FILTER (WHERE r.metric = 'supplyAirTemp') AS supply_air_c,
               max(d.value) AS cooling_efficiency
        FROM sensor_readings r
        LEFT JOIN derived_metrics d
               ON d.time = r.time AND d.entity_id = r.entity_id AND d.metric = 'coolingEfficiency'
        WHERE r.entity_id LIKE 'AC-%' AND r.quality = 'good'
        GROUP BY r.time, r.entity_id
        ORDER BY r.time, r.entity_id""",
    # each ML forecast lined up with what the sensor actually read 15 minutes later
    "forecast_vs_actual.csv": """
        SELECT p.time + interval '15 minutes' AS target_time, p.entity_id AS room_id,
               p.value AS predicted_c, a.value AS actual_c, round((p.value - a.value)::numeric, 2) AS error_c
        FROM derived_metrics p
        JOIN sensor_readings a
          ON a.entity_id = p.entity_id AND a.metric = 'temperature' AND a.quality = 'good'
         AND a.time = p.time + interval '15 minutes'
        WHERE p.metric = 'predictedTemp'
        ORDER BY target_time, room_id""",
    "alerts.csv": """
        SELECT time AS opened_at, resolved_at, alert_type, entity_id, severity, message,
               round(extract(epoch FROM (resolved_at - time)) / 60) AS duration_min
        FROM alert_log ORDER BY time""",
    "energy.csv": """
        SELECT time, value AS total_energy_kwh
        FROM derived_metrics WHERE metric = 'totalEnergyKwh' ORDER BY time""",
    "data_quality.csv": """
        SELECT entity_id, metric, quality, count(*) AS readings
        FROM sensor_readings GROUP BY entity_id, metric, quality ORDER BY entity_id, metric, quality""",
    # the raw long-format table, everything included
    "sensor_readings_raw.csv": """
        SELECT time, sensor_id, entity_id, metric, value, quality
        FROM sensor_readings ORDER BY time, sensor_id""",
}


def main():
    OUT.mkdir(exist_ok=True)
    with psycopg.connect(DSN) as conn:
        for filename, query in QUERIES.items():
            with conn.cursor() as cur:
                cur.execute(query)
                header = [col.name for col in cur.description]
                rows = cur.fetchall()
            with open(OUT / filename, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(header)
                writer.writerows(rows)
            print(f"{filename:<26} {len(rows):>6} rows")
    print(f"\nSaved to {OUT}")


if __name__ == "__main__":
    main()